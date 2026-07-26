# Architecture

## High-level

```
                       Hermes container
                       (this LLM runtime)
                              |
                              v  (SSH to docker daemon)
+-----------------+     +--------------+     +-----------------+
| exchange APIs   | <-> | arbitrage-   | --> | arbitrage-      |
| (Binance, Bybit,|     | scanner      |     | backend         |
| OKX, KuCoin,    |     | container    |     | (FastAPI +      |
| Kraken, Hyper-  |     |              |     |  background     |
| liquid, etc.)   |     |              |     |  workers)       |
+-----------------+     +--------------+     +-----------------+
                              |                       |
                              v                       v
                        +-----------+         +------------------+
                        | Postgres  |  <----  | Redis            |
                        | (server02)|         | (server03)       |
                        +-----------+         +------------------+
```

The split into three containers (`backend`, `scanner`, `tri-scanner`)
plus shared infra (`postgres`, `redis`) is intentional:

- The **scanner** can be redeployed independently (faster iteration
  on funding detection logic).
- The **tri-scanner** has a different cadence (5–30 s) and lifespan
  (long-lived WS feed); it never shares an event loop with the
  funding scanner.
- The **backend** owns all the stateful logic: risk gate, execution,
  position monitor, exchange reconciler, REST/WS surface.

## Backend service topology (Fase 8.0+)

The FastAPI lifespan spawns several long-running background tasks
when `BOT_ENABLED=true` (default). They are NOT separate processes;
they are asyncio tasks on the backend event loop, all sharing one
DB engine + one Redis pool.

```
                    FastAPI process
                +--------------------------------+
                |                                |
                |   lifespan                     |
                |   - funding-bot loop           | <-- scan+execute
                |   - position-monitor loop      | <-- SL/TP/funding
                |   - exchange-reconciler loop   | <-- drift correction
                |   - redis-subscriber loop      | <-- WS broadcast
                |                                |
                |   REST + WS routers            |
                |   - /opportunities             |
                |   - /positions                 |
                |   - /orders (preview, execute) |
                |   - /triangular/*              |
                |   - /settings (CRUD)           |
                |   - /bot/pause, /bot/resume    |
                |   - /metrics, /health          |
                |   - WS: /opportunities,        |
                |       /triangular-opportunities|
                +--------------+-----------------+
                               |
              +----------------+----------------+
              v                v                v
        Postgres          Redis (cache   ccxt + native
        (state,           + pubsub)       WS to exchanges
        journal)
```

## Module map

```
backend/app/
  main.py            FastAPI factory + lifespan + health/exchanges
  metrics.py         Prometheus counters (RISK_EVALUATIONS_TOTAL, etc.)
  config.py          Pydantic Settings, reads backend/.env
  models/            SQLAlchemy 2.0 async ORM (Base, tables, db engine)
    __init__.py        - Opportunity, Order, Position, Trade, Exchange
                        - RiskStateRow (single-row table for risk counters)
                        - AppSetting, AppSettingHistory (hot-reload)
                        - db (lazy engine + session factory)
  schemas/           Pydantic request/response schemas (api/ boundaries)
    settings.py
    ...
  security/          Fernet vault + auth (to be expanded in Fase 4+)
  core/              Pure-Python domain (frozen dataclasses, pure funcs)
    models.py        - FundingSnapshot, Opportunity, ScanResult
                     - TopOfBook, Triangle
    arbitrage.py     - find_opportunities() -- pure ranking
    fees.py          - round_trip_cost_pct, net_apr, break_even_days
    exchanges.py     - ExchangeClient (ccxt + thread pool)
    scanner.py       - scan() -- I/O orchestrator
    scan_config.py   - ScanConfig dataclass
    render.py        - rich / chart / json / csv export
  risk/              BrokeBot risk gate
    risk_manager.py  - RiskManager + RiskVerdict + DailyRiskState + EquityState
  api/               FastAPI routers
    health, exchanges, opportunities, orders, positions
    bot (pause/resume/status/close_position)
    mark_prices, backtest, metrics, settings
    websocket (redis subscriber + per-channel ConnectionManager)
    triangular (cycles CRUD + execute)
  services/          Business logic
    scanner.py            - per-cycle scan, publishes to Redis
    scanner_scheduler.py  - lifespan integration
    funding_bot.py        - main bot loop (scan + risk gate + execute)
    signal_generator.py   - entry filter chain
    signal_filters.py     - one filter per rule (5 rules)
    indicators.py         - ATR, EMA
    execution.py          - paper trade + Position materialisation
    live_executor.py      - ccxt-backed execution (Fase 8.9)
    live_providers.py     - per-venue live data providers
    mark_prices.py        - mark+last price cache
    orderbook_stream.py   - L2 WS feed (triangular)
    tri_scanner.py        - triangle detector
    tri_scanner_control.py- daemon control (pause / run_now / status)
    run_tri_scanner.py    - lifespan integration
    tri_executor.py       - leg-by-leg execution (DRY_RUN or live)
    tri_live_connector.py - ccxt-backed triangular legs
    position_monitor.py   - SL/TP + funding-window enforcer
    reconciler.py         - close position on rule breach
    exchange_reconciler.py- exchange-state drift correction
    risk_state_repository.py- persistence for RiskManager counters
    settings_service.py   - CRUD + cache for AppSetting
    settings_repository.py- Postgres-backed AppSetting storage
    decision_logger.py    - JSONL audit (per decision, per trade)
    alerts.py             - stub for Telegram / webhook fan-out
    metrics.py            - service-level metric helpers
  utils/
    logger.py        structlog config (JSON in prod, console in dev)
  alembic/           Schema migrations (versions/0001_*.py etc.)
```

## Data flow: one scan tick (funding-rate)

```
funding-bot loop (every SCANNER_INTERVAL_SECONDS = 60s)
  │
  ├─ ccxt bulk fetch: fundingRate snapshots from every enabled venue
  │
  ├─ dedupe by (asset, venue); apply volume + min_spread filters
  │
  ├─ for each (long_leg, short_leg) pair:
  │     compute round_trip_cost + net_apr + break_even_days
  │
  ├─ for each opportunity that clears the spread filter:
  │     pass through RiskManager.evaluate_entry()
  │       ├── drawdown?  daily loss?  consecutive?  trades_today?
  │       ├── entries_this_funding_interval?
  │       └── min_net_apr?  (5% by default)
  │
  ├─ approved opps -> ExecutionService.place_delta_neutral()
  │     ├── DRY_RUN=true:  paper orders, no ccxt call
  │     └── DRY_RUN=false: ccxt.create_order (parallel via asyncio.gather)
  │
  ├─ persist Opportunity + Order*2 + Position rows
  │
  ├─ publish to Redis (channel: funding:opportunities)
  │     -> backend WS handler broadcasts to connected clients
  │
  └─ record_trade_open() on RiskManager + RiskStateRepository.update()
```

## Data flow: one scan tick (triangular)

```
tri-scanner loop (every TRIANGULAR_INTERVAL_SECONDS = 30s)
  │
  ├─ OrderbookStream.snapshot()  (in-process L2 state)
  │
  ├─ detector: walk every 3-symbol cycle, compute (bid/ask)
  │     product, find those where (product - 1)*10000 > min_edge_bps
  │
  ├─ for each cycle that clears the spread + min_edge_bps filter:
  │     pass through RiskManager.evaluate_triangle()  (separate path)
  │
  ├─ approved cycles -> TriangularExecutor.execute()
  │     ├── leg 1: place_leg()  (await fill OR leg_timeout)
  │     ├── leg 2: place_leg()  (only if leg 1 filled)
  │     ├── leg 3: place_leg()  (only if leg 2 filled)
  │     └── on any failure: unwind_leg() the legs that filled
  │
  └─ persist Triangle + LegOutcome*3 + (live mode) Order rows
```

The triangular path is fundamentally different from funding because
each leg is a real-time race against the order book; the executor
tracks fills per leg and unwinds the partial cycle if any leg
doesn't fill in time.

## Design decisions

| Decision | Rationale | Source |
|---|---|---|
| **DRY_RUN default true** | Every operator's first 24 h is on paper; live mode requires explicit confirmation. | BrokeBot R1 |
| **Risk gate fails fast on first breach** | The risk manager returns a `RiskVerdict` on the first check that fails (drawdown → daily loss → consecutive → trades_today → entries → min_apr). One pass per entry, no retries. | BrokeBot R5-R9 |
| **Stateless `RiskManager`, injected `DailyRiskState` + `EquityState`** | The state is the only thing that needs to be persisted; the gate itself is a pure function of (state, opportunity). | BrokeBot port |
| **One-row `risk_state` table** | Counters are scalar (int + decimals + date); a single-row table is enough. Versioned for last-write-wins concurrency. | Fase 8.6.C |
| **Pydantic frozen dataclasses for domain models** | All opportunity / snapshot / cycle objects are immutable; transformations return new instances. No hidden state, no surprise mutations. | CryptoFundingArb style |
| **ccxt for I/O, not for execution** | ccxt unifies the 6 venues' REST + WS surface but is too generic for triangular legs. Native `ccxt.create_order` works for both scanners' execution; the difference is the leg-timeout loop. | brokerbot + godzilla.dev fusion |
| **One event loop per process, not per task** | The backend's lifespan runs the bot + monitor + reconciler on ONE asyncio loop. This is simpler than godzilla.dev's multi-process model and sufficient because the only blocking call (`ccxt.fetchClosedOrders`) is wrapped in `asyncio.to_thread`. | godzilla.dev deferred to Fase 10+ |
| **Vite proxy + nginx + FastAPI** | The frontend dev server proxies `/api` + `/ws` to the backend, so the browser sees same-origin requests in dev. In prod, nginx serves the SPA + proxies to uvicorn. | Fase 5 standard |
| **Fernet vault for API keys** | Exchange keys are stored Fernet-encrypted (`FERNET_MASTER_KEY`), decrypted only when an exchange client is built (in-memory, never logged). The trade-off is key rotation = re-keying every entry, which is the right semantics. | Fase 4 plan |

## Sources of truth (SSOT)

- **Risk rules** (R1-R9): `app/risk/risk_manager.py`. The `BrokeBot` original is in `/home/borisduin/docker/sandbox/workspace/arbitraje/brokerbot/`.
- **Domain models** (frozen dataclasses): `app/core/models.py`. Ported from `crypto-funding-arb/src/`.
- **Scanner engine**: `app/core/arbitrage.py` + `app/core/scanner.py`. The `CryptoFundingArb` port.
- **Triangular detector + executor**: `app/services/tri_scanner.py` + `app/services/tri_executor.py`. The `crypto-triangular-arbitrage-engine` + `godzilla.dev` port.
- **Live execution**: `app/services/live_executor.py` (Fase 8.9). `ccxt`-backed.

When the same idea exists in multiple source projects, ONE is the
canonical source; the others are deprecated. The merge is documented
in commit messages, not in code.

## Data flow: live execution (delta-neutral funding-rate)

```
LiveExecutor.place_delta_neutral(opportunity_id, quantity, client_tag)
  │
  ├─ Fetch opportunity from DB (raise if not found)
  │
  ├─ Resolve long/short exchange + pair (FK or create on the fly)
  │
  ├─ Build ccxt clients with API creds (env: {CCXT_ID}_API_KEY / _SECRET)
  │     - sandbox mode ON by default (LIVE_TRADING != 'mainnet' = testnet)
  │
  ├─ Submit both legs in PARALLEL via asyncio.gather:
  │     - long  leg: ccxt.create_order(side="buy",  type="market", clientOrderId=...)
  │     - short leg: ccxt.create_order(side="sell", type="market", clientOrderId=...)
  │     - Persist both Order rows as PENDING (status=PENDING, is_paper=False)
  │
  ├─ If one submission FAILED -> cancel the other leg + raise LiveTradingError
  │
  ├─ Poll both legs for FILLED status (asyncio.gather, fetch_order every 1s)
  │     - timeout: 30s (DEFAULT_FILL_TIMEOUT_S)
  │     - on status in (closed, filled) -> return fill dict
  │     - on status in (canceled, rejected, expired) -> raise LiveTradingError
  │
  ├─ If one fill FAILED -> cancel the other + raise LiveTradingError
  │
  └─ _finalise_filled(): flip Orders to FILLED, write Order.fee_paid from
     ccxt fill payload, create Position (status=OPEN), mark Opportunity
     EXECUTED, return position.id

  Caller (ExecutionService._place_delta_neutral_live) reshapes to
  ExecutionResult(success=True, position_id=position_id).

  Errors at any step -> LiveTradingError -> ExecutionResult(success=False, ...).
  Opportunity status stays "new" so a future tick re-evaluates.
```

**Paper vs live difference**:

| | Paper (`DRY_RUN=true`) | Live (`DRY_RUN=false`) |
|---|---|---|
| Order source | local in-memory `Order` rows | ccxt `create_order` per leg |
| Order status at create | FILLED (immediate) | PENDING, polled until fill |
| Fills | synthetic, 100% at requested price | real, partial fills possible |
| Fees | 0 (paper has no fees) | from ccxt fill payload, persisted on Order |
| Position creation | inside `place_delta_neutral` | inside `_finalise_filled` |
| Return value | `position_id` (from local Position) | `position_id` (from `position.id` after commit) |

**Fee propagation**:

- `live_executor._finalise_filled` writes `Order.fee_paid` per leg from
  the ccxt `fee.cost` field of the fill payload.
- `reconciler.close_position` reads `Order.fee_paid` from both legs
  at close time and writes the sum to `Trade.fees_paid`. The
  `fees_paid` parameter on `close_position` is a fallback for
  callers that do not have Order rows yet (paper path in the test
  suite); when Order rows exist, the sum of their `fee_paid` wins.
- This means a live position that closes correctly carries the
  per-leg fees from the exchange into the closing Trade. A paper
  position carries 0.

**DRY_RUN gate**:

- `settings.DRY_RUN=true` (default): `ExecutionService.place_delta_neutral`
  takes the paper path.
- `settings.DRY_RUN=false` + `LIVE_TRADING != 'mainnet'` (default):
  live path, but ccxt routes to testnet (no real money).
- `settings.DRY_RUN=false` + `LIVE_TRADING=mainnet`: live path on
  production exchanges. **Requires explicit Boris confirmation**
  per the SOUL.md trading disclaimer; default is testnet for
  safety.

## Where to look

- API contracts → [`API.md`](API.md)
- Library choices and risks → [`DEPENDENCIES.md`](DEPENDENCIES.md)
- How to run / extend tests → [`TESTING.md`](TESTING.md)
- User flows + going live → [`../user/USAGE.md`](../user/USAGE.md)
