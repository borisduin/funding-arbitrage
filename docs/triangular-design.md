# Triangular Arbitrage - Design (Fase 8)

## What & why

Triangular arbitrage: a cycle A->B->C->A on the same exchange, where
the implied cross-rate is cheaper than directly trading A->C. Edge is
detected from orderbook top-of-book (bid/ask), executed as 3 market
orders back-to-back.

Why add it: orthogonal signal to cross-exchange funding. Different
rate-of-decay (sub-second vs hours) and different venues best (tight
books matter more than spread depth). Together they share the same
risk manager and execution, but live on separate scan cycles and
separate data paths.

## Data flow (target)

```
WebSocket orderbook stream per exchange (Binance, OKX, Bybit initially)
        |
        v
[TopOfBook] in-process state per symbol per venue (race-free RLock)
        |
        v
[detect_triangles()] called periodically (every 50-200 ms)
        |
        v
[RiskManager.tri_evaluate()] decides approve/reject (leg-break protection etc.)
        |
        v
[ExecutionService.place_triangle()] sends 3 market orders with timeouts
        |
        v
[Postgres] triangle_opportunities + triangle_executions tables
[Prometheus] triangle_cycles_total, triangle_fills_total, ...
[Redis]   channel "triangles:new" for live dashboard
```

## What needs to be added

### Phase 8.0 - Pure detection (no I/O)

- `app/core/models.py`: add `Triangle` dataclass
  (cycle, edge_bps, required_size_usd, venues, etc).
- `app/core/triangular.py`: `detect_triangles(universe, top_of_book, fee) -> tuple[Triangle, ...]`.
  Pure function: same architecture as `app/core/arbitrage.py`.
- `app/core/triangular.py`: `triangular_edge_bps(legs, fee_bps) -> Decimal`.
- Unit tests: synthetic orderbook -> expect specific triangles.

### Phase 8.1 - WebSocket orderbook stream

- `app/services/orderbook_stream.py`: per-venue WS subscriber,
  RLock-guarded in-process state, push-style update.
- Choose venues: Binance + OKX + Bybit first (ccxt `watch_order_book`
  supports these). Skip Hyperliquid (slow WS), gate.io, kucoin.
- Universe filter: `quote in {'USDT', 'USDC'}` only, `min_24h_volume` configurable.

### Phase 8.2 - Scanner service

- `app/services/tri_scanner.py`: `scan_tri_once() -> int` mirroring
  `scan_once` in scanner.py. Returns cycle count.
- Reuse `RiskManager.evaluate_entry()` for sizing + halt checks, but
  add `is_triangular: bool` flag to skip checks that don't apply
  (e.g. funding-rate threshold).
- DB persistence: either reuse `opportunities` table with
  `kind: enum('cross_exchange', 'triangular')` discriminator, OR new
  `triangle_opportunities` table. The latter is cleaner; recommend.
- Redis pub on `triangles:new` channel.

### Phase 8.3 - Risk + execution

- Leg-break protection:
  - Place leg 1 at market.
  - If filled within 100 ms: place leg 2.
  - If leg 2 filled within 100 ms: place leg 3.
  - If any leg fails: unwind (sell whatever we hold at market).
- Net timeout per cycle: 500 ms (configurable).
- Atomicity: best-effort. Partial fills leave a temporary inventory
  that the unwinder handles.
- Tri-specific risk gate:
  - Max position size per cycle (in USD).
  - Max cycles in flight simultaneously.
  - Max cycles per hour (avoid runaway).
  - Stop after 3 leg-breaks in 1 minute.

### Phase 8.4 - Dashboard wiring

- New endpoint `GET /triangles/recent` returning last N triangles (schema-mirrors opportunities).
- Frontend: new page "Triangular" with live cycle table.
- Prometheus metric family: `triangle_cycles_total{kind, outcome}`,
  `triangle_latency_seconds_bucket`, `triangle_legs_filled_total{leg}`,
  `triangle_pnl_usd_total`.
- Existing `/health` gets one new field: `triangles_enabled: bool`.

### Phase 8.5 - DRY_RUN promotion (mandatory)

- Default: `DRY_RUN=true` for triangular (already in `risk_gate`).
- Run for 24h, capture signal rate.
- Boris reviews false-positive rate before enabling live.
- Live toggle: `RIANGLER_LIVE_TR_ENABLED=true` in .env only after Boris approval.

## Risks & unknowns

1. **Self-stabilization** - signals last ~50ms. Reactivity is the dominant variable.
2. **WebSocket reliability** - ccxt unified streams are good but not perfect; need reconnect, backfill on restart.
3. **Leg break** - partial fill happens; without unwind we accumulate inventory that dies in the next funding cycle.
4. **Front-running** - signal is public to anyone with the same stream. Edge shrinks with crowd.
5. **Detection latency** - we discover the cycle AFTER the prices have changed; if our edge is < slippage + fees, it's noise.

Risks 1, 3, 4, 5 are execution-side. Even with risk gate, triangular
is fundamentally higher variance than cross-exchange funding. The
funding pipeline emits dozens of signals/day with 1 trade/hour that
lasts days. Triangular emits thousands of signals/hour with 3 trades
each lasting <500ms. They are NOT comparable in risk/return profile.

The DRY_RUN-for-24h gate is therefore non-negotiable: live triangular
without verified backtest + paper run is how retail triangular loses
money.

## Open decisions

- Should triangular be its own scanner service (recommended) or a
  branch inside `scanner.py`? Recommend the former because timer
  intervals differ by 100x.
- DB schema: new tables vs discriminator on existing `opportunities`?
  Recommend new tables for clarity.
- Frontend: new page or share /opportunities with kind filter?
  Recommend new page (different mental model, no funding rate).
- Whether to use cross-exchange or same-exchange WS for the leg prices
  - we want SAME exchange (atomicity, slippage). Don't cross venues
  mid-cycle.

## Where this interacts with existing code

- Reuses: `risk_manager.py` (with `is_triangular` flag), `execution.py`
  (with timeout hooks), `exchanges.py` (ccxt adapter), the Redis pub/sub
  channel pattern, the Prometheus metric infrastructure (Fase 6.2),
  the `db.session_factory` ORM plumbing.
- Does NOT touch: `arbitrage.py` (cross-exchange funding detection,
  unrelated), `mark_prices.py` (top-of-book snapshots, but a different
  library), the funding-rate scanner subprocess.
- Adds: `triangular.py`, `tri_scanner.py`, `orderbook_stream.py`,
  `triangles` API endpoint, 2 DB tables, frontend page.

This is additive: Fase 8.0..8.4 can be developed, tested, and
deployed without breaking the funding-arbitrage path. The shared
`RiskManager` is the only place that needs both kinds of input handled
correctly.

## Out of scope (Fase 9+)

- Triangular that crosses exchanges (exchange_A -> exchange_B -> exchange_C -> exchange_A).
- Statistical / ML-driven cycle prediction.
- Multi-leg (>3) cycles.
- Orderbook imbalance signals beyond top-of-book.

These are intentionally deferred. They need data + correctness
research beyond what this design defines.

## Done when

All Fase 8.0..8.4 ticked, DRY_RUN running 24h with no crash + observable
fill rate, P95 false-positive rate < threshold.
