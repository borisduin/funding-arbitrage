# Roadmap

## Fase 0+1 (this commit)

- [x] Project structure
- [x] Pydantic Settings config
- [x] SQLAlchemy 2.x async models (Exchange, Pair, Opportunity, Order, Position, Trade)
- [x] Alembic initial migration
- [x] FastAPI skeleton + lifespan + health check
- [x] BrokeBot risk manager ported (full rules + unit tests)
- [x] Hyperliquid native WebSocket connector skeleton
- [x] ccxt scanner stub
- [x] run_scanner.py one-shot
- [x] docker-compose (db + redis + backend + scanner)
- [x] Skeleton routes: /opportunities, /orders/preview, /orders/execute, /positions, /positions/history, /ws/opportunities

## Fase 2: CryptoFundingArb core ✅ DONE

- [x] Port `fundingarb/domain/funding.py` (FundingSnapshot frozen dataclass).
- [x] Port `fundingarb/domain/arbitrage.py` (Opportunity, Pair, Rank).
- [x] Port `fundingarb/exchanges.py` (ccxt wrapper, bulk + threaded fallback).
- [x] Port `fundingarb/scanner.py` (cross-venue detection).
- [x] Port `fundingarb/fees.py` (per-venue maker/taker, round-trip, break-even).
- [x] Port `fundingarb/render.py` (rich tables) -> moved to `app/core/render.py`.
- [x] Wire scanner output to DB (persist Opportunity rows).
- [x] Wire scanner output to Redis pub/sub (`opportunities:new`).

## Fase 3: Risk gate full port ✅ DONE

- [x] Port BrokeBot signal_generator.py -> app/services/signal_generator.py.
- [x] Port BrokeBot indicators.py (ATR, EMA) -> app/services/indicators.py.
- [x] Port BrokeBot logger.py JSONL -> app/utils/logger.py (structlog-based).
- [x] Add config.DRY_RUN plumbing end-to-end (gated behind `/orders/execute` 403 when DRY_RUN=true).

## Fase 4: Execution engine ✅ DONE

- [x] Order manager (lifecycle, retries, partial fills) -> app/services/execution.py.
- [x] Position tracker (open/close/PnL) -> app/services/execution.py + app/services/mark_prices.py.
- [x] Trade reconciler (exchange vs local state) -> app/services/reconciler.py.
- [x] Manual mode (POST /orders/preview + /orders/execute with confirmation).
- [x] Auto mode (asyncio scheduler-loop in scanner, `--loop` flag, SCANNER_LOOP env).
- [x] API key vault (Fernet encryption, master key from FERNET_MASTER_KEY) -> app/services/vault.py.
- [x] Decision logger (JSONL audit trail) -> app/services/decision_logger.py.

## Fase 5: Frontend dashboard ✅ DONE (Svelte 4 + Vite + nginx, not React)

- [x] Svelte 4 + Vite + nginx scaffold (port 5173, reverse-proxies /api + /ws to backend).
- [x] Page 1: Live opportunities table (WS /ws/opportunities).
- [x] Page 2: Open positions + PnL history.
- [x] Page 3: Manual order entry with risk preview.
- [x] Page 4: Risk settings (drawdown, daily loss caps) + DRY_RUN toggle.
- [ ] Page 5: Backtest viewer (deferred to Fase 7).

## Open follow-ups (carry-overs)

- [x] `positions.py:55` reads `entry_spread_pct=0.0` instead of pulling from the linked opportunity. (Resolved 2026-07-18: now joins `Opportunity.spread_pct` via `Position.opportunity_id` FK. Live verified: SOXS=24.42, FLOKI=32.30.)
- [x] Sincronizar ARCHITECTURE.md (todavia describe Fase 0+1). (Resolved 2026-07-18: now describes Fase 0+1+2+3+4+5 with modules, data flow, container deployment.)



## Fase 8: Triangular arbitrage (same exchange, A->B->C->A) - DESIGN ONLY

Approach: add a separate `tri_scanner` running alongside the funding
scanner. Three cycles detected per scan: USDT->BTC->ETH->USDT,
USDT->BTC->SOL->USDT, etc. The signal is **orderbook inefficiency**,
not funding-rate spread, so the data path is fundamentally different
(top-of-book L2 streams, not snapshot fetches).

Why triangular:
- Different signal source (orderbook inefficiency vs funding).
- Faster cycle (sub-second vs hours).
- Fits naturally next to cross-exchange funding: complementary
  strategies, not replacements.

Recommended phase split:

- [ ] **Fase 8.0** Triangular detection (pure function). `app/core/triangular.py: detect_triangles(symbols, top_of_book, fee) -> tuple[Triangle, ...]`. Plus unit tests with synthetic orderbook snapshots.
  STATUS 2026-07-18 PM: DONE. 12 tests in `tests/unit/test_triangular.py`. Implementation: pure function, no I/O. Helper `triangular_edge_bps()` for isolated numeric test. Closed-loop check via (quote of leg[i] == base of leg[i+1]) for orientation 1; reverse for orientation 2; returns max valid edge.
- [ ] **Fase 8.1** Orderbook streaming. `app/services/orderbook_stream.py` - WebSocket subscribers for top exchanges (Binance, OKX, Bybit). Update top-of-book state in-process.
  STATUS 2026-07-18 PM: DONE. 12 tests in `tests/unit/test_orderbook_stream.py`. ccxt.async_support WS, RLock-guarded state, reconnect loop on transient errors. NO real-WS smoke in CI (cost); manual via `docker logs`.
- [ ] **Fase 8.2** Triangular scanner service. `app/services/tri_scanner.py: scan_tri_once() -> int` (mirroring scan_once but for triangular). Reuses RiskManager gate.
  STATUS 2026-07-19 AM: DONE. New `RiskManager.evaluate_triangle()` method (reuses drawdown/daily/consec halts, swaps the APR threshold for caller-supplied `min_edge_bps`). 10 unit tests in `tests/unit/test_tri_scanner.py`. Counters: `triangles_detected_total`, `triangles_published_total`, `triangles_rejected_total{venue,reason}`. Redis channel `tri_opportunities:new`. Settings: `TRIANGULAR_MIN_EDGE_BPS=500.0`, `TRIANGULAR_INTERVAL_SECONDS=5`, `TRIANGULAR_FEE_BPS=10`. CI green: 198 passed, ruff clean, 85% coverage.
- [ ] **Fase 8.3** Triangular risk + execution. 3-leg market orders with **leg-break protection**: if leg 1 fills but leg 2 doesn't fill within X ms, unwind leg 1. Wire into existing execution engine or fork it.
  STATUS 2026-07-19 AM: DONE. `app/services/tri_executor.py` with `TriangularExecutor`, `LegOutcome`, `CycleResult`, `PaperTriangularConnector`, `TriangularConnector` protocol. Sides: BUY, BUY, SELL for the canonical USDT->BTC->ETH->USDT cycle. Leg timeout default 250ms. On any leg break, all filled legs are unwound (opposite-side market) before returning success=False. Risk gate via `RiskManager.evaluate_triangle` reused as defense-in-depth. 8 unit tests in `tests/unit/test_tri_executor.py`: happy path, leg-1 break, leg-2 break, risk reject, paper connector shape, immutability, CycleResult shape (success/failure). CI: 206 passed, 85% coverage, ruff clean.
- [ ] **Fase 8.4** Dashboard wiring. Add triangular signals to `/opportunities` and triangular trades to `/positions` endpoints. Add Prometheus metric family.
  STATUS 2026-07-19 AM: DONE. New model `TriangularOpportunity` + alembic `0002_triangular_opportunities.py`. New endpoints: `GET /triangular-opportunities` (paginated detected cycles), `GET /triangular-cycles` (groups 3 filled legs into 1 cycle via regex `tri-<6hex>-<12hex>`). Wire in `app/main.py`. `tri_scanner.persist_and_publish` now persists the row + publishes to Redis with the row id. 9 tests in `tests/unit/test_tri_dashboard_endpoints.py`: empty list, persisted rows, status filter, payload shape, limit, legacy-id rejection, partial-fill rejection, real-executor grouping, cycle payload shape. Cycle tag is now generated once per cycle (shared by 3 legs) instead of one UUID per order - the canonical client_order_id format is `tri-<6hex>-<12hex>`. Frontend dashboard wiring intentionally out of scope (Svelte code is another session).
- [ ] **Fase 8.5** DRY_RUN promotion. Run triangular scanner in DRY_RUN mode for 24h. Boris reviews false-positive rate before live.

Design references:
- `crypto-triangular-arbitrage-engine/` (sibling project) shows the architecture but the trading logic is proprietary. Use as inspiration, do NOT port directly.
- The 6 cross-exchange funding patterns (frozen dataclasses, no I/O in core/, separate scan service) carry over unchanged.

Risks:
- Triangular self-stabilizes fast. ~40ms execution budget. Realistic DRY_RUN volume = many signals/day, very few fills.
- Leg-break (partial fill) is the #1 execution risk; needs explicit timeout + unwind logic.
- Front-running: signal observable on exchange makes pure retail triangular hard; this is the elephant in the room.

ROADMAP CARRIED FROM ORIGINAL FUSION TARGETS:
- [ ] Page 5: Backtest viewer (deferred to Fase 7).
- [ ] Fase 7: Backtest viewer (replaces deferred Page 5).
- [ ] Fase 6.2: Prometheus metrics endpoint (DONE 2026-07-18, needs final battery run).
- [ ] Fase 6.3: Sentry / OpenTelemetry traces.
- [ ] Fase 6.4: pg_dump backup (HANDLED OUTSIDE APP per Boris 2026-07-18).

## Decision taken (2026-07-18): hold the line on skill count

3 SSOs created in cross-profile space (headroom-tool, codegraph-tool,
compression-without-proxy later merged into headroom-tool). No new
skills unless Boris explicitly asks, the same question is answered
differently in 2+ existing skills, or a new cross-cutting concern emerges.

## Fase 6: Deploy + observability

- [x] CI (lint + test + image build). `.github/workflows/ci.yml` ready for GitHub.
      Local equivalent: `backend/scripts/ci.sh fast|full|fix`. Verified locally
      2026-07-18: 159 tests pass, ruff clean, 86% coverage, image builds.
      `fix` mode uses bind-mount so ruff changes persist on host.
- [x] Prometheus metrics endpoint (Fase 6.2). `/metrics` route + 8 metrics + tests in `tests/unit/test_metrics.py`. Not yet live-verified (no rebuild done in this session per on-demand battery rule).
- [ ] Sentry / OpenTelemetry traces (Fase 6.3 - needs external account, deferred).
- [x] nginx in front of backend + frontend (done in Fase 5 for frontend).
- [ ] Backup strategy for PostgreSQL (daily pg_dump, Fase 6.4). Handled OUTSIDE the app (Boris directive 2026-07-18): app should not own its own DB backups.
