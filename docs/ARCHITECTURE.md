# Architecture (Fase 0+1+2+3+4+5 done; Fase 6 in progress)

```
                    +-------------------+
                    |    Frontend       |  Svelte 4 + Vite + nginx
                    |    (port 5173)    |  (Fase 5 done; was React/Vue/Svelte)
                    +---------+---------+
                              |  HTTP + WS via /api + /ws reverse-proxy
                              v
+-------------+      +---------+---------+      +-----------------+
|   Scanner   |<---->|   FastAPI Backend  |<---->|  PostgreSQL 16   |
|  (asyncio   |      |    (uvicorn :8000) |      |  (asyncpg)       |
|   daemon)   |      +---------+---------+      +-----------------+
| SCANNER_LOOP|                |
+-------------+                v
                        +------+------+
                        |   Redis 7   |  pub/sub: opportunities:new
                        |             |  cache: last funding snapshots
                        +------+------+

   Modules (inside backend/app):
     +-- core/         Domain layer (frozen dataclasses + CryptoFundingArb port) - Fase 2
     |   +-- funding.py, fees.py, arbitrage.py, exchanges.py
     |   +-- scanner.py, models.py, symbols.py, render.py
     |   +-- config.py, settings_compat.py
     +-- risk/         BrokeBot risk manager port (stateless, 9 rules) - Fase 0+1
     +-- connectors/   Exchange APIs (Hyperliquid native WS + ccxt) - Fase 2
     +-- models/       SQLAlchemy 2.x async (6 tables: exchanges, pairs,
     |                 opportunities, orders, positions, trades) - Fase 0+1
     +-- api/          FastAPI routes (REST + WS): /opportunities,
     |                 /orders/{preview,execute}, /positions, /mark-prices,
     |                 /ws/opportunities - Fases 0+1 + 4
     +-- services/     Orchestration layer:
     |   +-- scanner.py (DB+Redis publisher)        - Fase 2
     |   +-- execution.py (OrderPlan + lifecycle)   - Fase 4
     |   +-- reconciler.py (exchange vs local)      - Fase 4
     |   +-- mark_prices.py (mark price tracker)    - Fase 4
     |   +-- indicators.py (ATR, EMA)              - Fase 3
     |   +-- signal_generator.py (entry filters)    - Fase 3
     |   +-- decision_logger.py (JSONL audit trail) - Fase 3
     |   +-- vault.py (Fernet API key encryption)   - Fase 4
     +-- utils/        structlog config + helpers
```

## Layered rules (enforced, never broken)

- `core/` is the algorithmic domain layer. No I/O, no network, no DB.
  All exchange interaction goes through `connectors/`.
- `connectors/` is the only place that touches exchange APIs.
- `risk/` is consulted BEFORE any order. Stateless, deterministic.
- `services/` orchestrates `core/` + `connectors/` + `risk/` + `models/`.
- `api/` is the only HTTP entry point.
- `models/` is the only DB touchpoint (via SQLAlchemy 2.x async).

## Data flow (Fase 5; production)

```
Scanner tick (every SCANNER_INTERVAL_SECONDS, daemon mode):
  1. connectors.exchanges.fetch_funding_snapshots() -> list[FundingSnapshot]
     (ccxt bulk + threaded per-symbol fallback, 6 venues)
  2. core.scanner.detect_opportunities(snapshots) -> list[Opportunity]
  3. For each opportunity:
     a. signals.generate_entry_signal(...) -> Signal              [Fase 3]
     b. risk.RiskManager.evaluate_entry(...) -> RiskVerdict        [Fase 0+1]
     c. If approved:
        - execution.build_order_plan(...) -> OrderPlan            [Fase 4]
        - vault.encrypt(api_key)                                  [Fase 4]
        - if DRY_RUN: log "would execute" + persist Order/Position
        - else: connectors.exchanges.place_order(...) -> Order    [gated: Boris explicit]
  4. Persist Opportunity to PostgreSQL
  5. Publish approved opportunities to Redis channel "opportunities:new"
  6. WS clients subscribed to /ws/opportunities receive the broadcast
  7. Frontend (Svelte+Vite+nginx :5173) renders live opportunities table
```

## Risk gate (BrokeBot port, 9 rules, evaluated in order)

1. Drawdown check (vs MAX_DRAWDOWN_PCT = 15%).
2. Daily loss check (vs MAX_DAILY_LOSS_PCT = 2%).
3. Consecutive losses (vs MAX_CONSECUTIVE_LOSSES = 2).
4. Trades per day (vs MAX_TRADES_PER_DAY = 4).
5. Entries per funding interval (vs MAX_ENTRIES_PER_FUNDING = 2).
6. Min net APR (vs SCANNER_MIN_SPREAD_PCT).
7. Position sizing = RISK_PER_TRADE_PCT% * equity / (ATR * ATR_STOP_MULTIPLIER).
8. DRY_RUN check (live trading requires explicit confirmation; default = paper).
9. Emergency exit on spread widening or rapid price moves.

DRY_RUN=true is the deployment default. Live mode is gated behind explicit
Boris confirmation and `settings.DRY_RUN = false`. The `/orders/execute`
endpoint returns 403 when DRY_RUN=true (verified).

## Container deployment (Fase 5)

- 4 containers share the external `infra_global` Docker network.
  - `arbitrage-backend` (funding-arbitrage-app:latest, port 8000)
  - `arbitraje-frontend` (arbitraje-frontend-app:latest, port 5173)
  - `redis-cache` (port 6379, on server03)
  - `postgres` (port 5432, on server02, db `arbitrage`)
- Backend and scanner services share the same image
  (`funding-arbitrage-app:latest`) — the Dockerfile `COPY . .` snapshots
  the source tree at build time. `docker compose run --rm backend pytest`
  auto-rebuilds when source files change.
- Frontend uses nginx to reverse-proxy `/api` and `/ws` to the backend
  over the shared network.

## Verified end-to-end (2026-07-18)

- 159/159 unit tests pass (`docker compose run --rm backend pytest`).
- Scanner --loop mode (production daemon) verified: 2+ iterations in ~80s,
  publishes to `opportunities:new`, persists opportunities, sleeps between
  iterations.
- `/health` returns `{"status":"ok","dry_run":"True","version":"0.1.0"}`.
- Live API: SOXS position reports `entry_spread_pct: 24.42` (was 0.0
  before 2026-07-18 fix that joins Opportunity.spread_pct via
  Position.opportunity_id FK).

## Roadmap

See `docs/ROADMAP.md` for the full phase breakdown. Fase 6 (CI /
Prometheus / Sentry-OTel / pg_dump backup) is the only remaining phase.
