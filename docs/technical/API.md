# API Reference

Base URL (prod): `http://<server03>:8000`
Base URL (dev compose): `http://<server03>:5173` (Vite proxy → backend on `:8000`)

All bodies are JSON. Times are ISO 8601 UTC. Decimals are strings
(precision-preserving across JSON).

The live API surface may have moved by the time you read this —
verify with `GET /openapi.json` (FastAPI auto-doc).

## Conventions

- **DRY_RUN gate**: `POST /orders/execute` returns `success=false,
  error="live trading not enabled in this profile (DRY_RUN=true)"`
  when `settings.DRY_RUN=true`. Live mode requires explicit
  operator confirmation AND a hot reload of `DRY_RUN` to `false`.
- **Confirmation literal**: any endpoint that places a real order
  requires `"confirmation": "CONFIRM"` in the body. The exact string,
  not a boolean. Defence against accidental UI clicks.
- **Error envelope**: `{"detail": "human message"}` (FastAPI default).
  4xx for client errors (404, 409, 422), 5xx for backend errors.
  Intentional HTTPException is re-raised as-is (not caught by the
  broad `except Exception` handlers — see
  `app/api/settings.py` for the canonical pattern).
- **Auth**: every endpoint requires a session cookie or an
  `X-Internal-Token` header. The public `GET /health` and
  `GET /exchanges` are exceptions for liveness probes.

## Ops + meta

### `GET /health`

Liveness + readiness. No DB.

```json
{ "status": "ok", "env": "development", "dry_run": "True", "version": "0.1.0" }
```

### `GET /exchanges`

```json
{ "enabled": ["binanceusdm", "bybit", "okx", "kucoin", "kraken", "hyperliquid"] }
```

### `GET /metrics`

Prometheus exposition format. Includes:
- `RISK_EVALUATIONS_TOTAL{approved, reason}` — risk-gate verdicts
  (reason buckets: drawdown, daily_loss, consecutive_losses,
  trades_per_day, entries_per_funding, low_apr, passed, other).
- `http_requests_total{method, path, status}` — HTTP middleware.
- `ws_connections{channel}` — current WS connection count.

## Funding-rate scanner

### `GET /opportunities`

Query: `limit` (default 100), `min_net_apr_pct` (optional).

```json
[
  {
    "id": "uuid",
    "asset": "BTC",
    "long_venue": "bybit",
    "short_venue": "binanceusdm",
    "long_apr": 5.0,
    "short_apr": 45.0,
    "gross_apr": 40.0,
    "net_apr": 36.5,
    "round_trip_cost_pct": 0.05,
    "break_even_days": 0.5,
    "interval_hours": 8,
    "ts": "2026-07-25T03:33:00Z"
  }
]
```

### `GET /opportunities/latest`

Single opportunity, `null` if the scanner hasn't ticked yet.

## Positions

### `GET /positions`

All open positions.

### `GET /positions/history`

Closed positions (materialised `trade` rows).

### `POST /positions/{position_id}/close`

Body: `{"reason": "manual_close" | "stop_loss" | "take_profit" | "funding_window"}`.

Returns the close result + updated `risk_state`.

## Orders (manual mode)

### `POST /orders/preview`

Body:
```json
{
  "opportunity_id": "uuid",
  "asset": "BTC",
  "entry_price_long": "65000.00",
  "entry_price_short": "65010.00"
}
```

Response:
```json
{
  "approved": true,
  "reason": "all risk gates passed",
  "opportunity_id": "uuid",
  "long_size_asset": "0.25",
  "stop_loss": "64960.00",
  "take_profit": "65020.00",
  "expected_net_apr_pct": 36.5
}
```

### `POST /orders/execute`

Request body (same as preview, plus a literal confirmation token):

```json
{
  "opportunity_id": "uuid",
  "asset": "BTC",
  "entry_price_long": "65000.00",
  "entry_price_short": "65010.00",
  "quantity": "0.01",
  "confirmation": "CONFIRM"
}
```

`confirmation` MUST be the literal string `"CONFIRM"`. The exact
string, not a boolean. Defence against accidental UI clicks. Any
other value (including `"confirm"`, `"Confirm"`, `true`, `1`)
returns 400 with `detail: 'confirmation must be the literal "CONFIRM"'`.

In DRY_RUN (`settings.DRY_RUN=true`, default): paper orders are
placed. Two `Order` rows (status `FILLED`, `is_paper=true`) and
one `Position` row are created. `risk_state` is updated.

In LIVE mode (`settings.DRY_RUN=false`): `ccxt.create_order` is
called for each leg in parallel via `asyncio.gather`. Fill is
polled via `fetch_order` every 1 s up to `execute_timeout_s`
(default 30). If one leg fails, the other is cancelled;
`LiveTradingError` is raised.

Per-leg fees (from the ccxt `fee.cost` field of the fill payload)
are written to `Order.fee_paid` and propagated to `Trade.fees_paid`
when the position is closed by the reconciler.

Response:
```json
{
  "success": true,
  "long_order_id": "...",
  "short_order_id": "...",
  "position_id": "uuid",
  "error": null
}
```

If `success=false`, `error` is a human-readable string from
`LiveTradingError` (live) or the exception (paper). The
Opportunity status stays `"new"` so a future tick re-evaluates.

## Bot control

### `POST /bot/pause` / `POST /bot/resume` / `GET /bot/status`

```json
{ "state": "running" | "paused", "task": "funding-bot", "last_tick_at": "...", "dry_run": true }
```

## Mark prices

### `GET /mark-prices`

Query: `long_venue`, `short_venue`, `symbol` (ccxt swap form,
e.g. `BTC/USDT:USDT`).

```json
{
  "symbol": "BTC/USDT:USDT",
  "long": { "venue": "binanceusdm", "mark": "65010.0", "last": "65005.0", "bid": "65004.0", "ask": "65006.0", "ts": "..." },
  "short": { "venue": "bybit", "mark": "65020.0", "last": "65015.0", "bid": "65014.0", "ask": "65016.0", "ts": "..." }
}
```

## Settings (hot-reloadable)

### `GET /settings` / `GET /settings/{key}` / `PUT /settings/{key}` / `DELETE /settings/{key}`

```json
{
  "key": "MAX_TRADES_PER_DAY",
  "value": "4",
  "value_type": "int",
  "description": "Hard cap per UTC day.",
  "updated_at": "...",
  "masked": false
}
```

- `DELETE` returns 204 on success, 404 if the key doesn't exist.
- `PUT` returns 200 on success, 422 on type mismatch.

### `POST /settings/{key}/reload`

Re-reads the row from Postgres into the in-process cache. Useful
when the DB was changed out-of-band.

### `POST /settings/reload-all`

Re-reads every row.

### `GET /settings/{key}/history`

Every change ever made to this key, with `changed_by` + `changed_at`.

## Triangular

### `GET /triangular/cycles`

`limit`, `min_edge_bps`, `status` (NEW | EXECUTED | FAILED | EXPIRED).

### `GET /triangular/cycles/{id}`

### `POST /triangular/cycles/{id}/execute`

Body: `{"confirmation": "CONFIRM"}`. Requires `TRIANGULAR_AUTO_EXECUTE=false`.

### `GET /triangular/status`

```json
{ "state": "running" | "paused", "scanner_task": "tri-scanner", "last_scan_at": "..." }
```

### `POST /triangular/pause` / `POST /triangular/resume`

## Backtest

### `GET /backtest/equity-curve`

Query: `from`, `to` (ISO 8601), `starting_equity` (default 10000).
Returns the equity curve from the persisted `opportunity` + `trade`
rows in the requested window.

### `GET /backtest/summary`

Aggregate stats for the same window: total trades, win rate,
Sharpe, max drawdown, total PnL.

## WebSockets

### `WS /opportunities`

Pushes a `JSON` message every time the funding-bot persists a new
opportunity. The client receives the same shape as `GET /opportunities`
list (one element per message).

Heartbeat: server sends a `ping` frame every 30 s. Clients that don't
respond with `pong` within 10 s are dropped.

### `WS /triangular-opportunities`

Same shape as `GET /triangular/cycles` per message.

## Secrets vault (Fase 4 stub)

### `POST /vault/{exchange_id}/key`

Body: `{"api_key": "...", "api_secret": "..."}`. Both are Fernet-encrypted
with `FERNET_MASTER_KEY` before being persisted. Plaintext is NEVER
echoed back; the response is `{"ok": true, "vault_id": "uuid"}`.

### `GET /vault/{exchange_id}/key`

Returns `{"api_key_masked": "ab...yz", "api_secret_masked": "***"}`.
Use the per-exchange client builder to decrypt in-process.

## Schemas

All Pydantic models live in `backend/app/schemas/`. The OpenAPI
schema is auto-generated by FastAPI and served at `/openapi.json`
and `/docs` (Swagger UI).

## Error codes

| Status | Meaning | Where |
|---|---|---|
| 400 | Validation error (Pydantic) | all POST/PUT endpoints |
| 401 | Missing or invalid auth | all |
| 403 | DRY_RUN gate (would-be live op) | `POST /orders/execute` |
| 404 | Resource not found | `DELETE /settings/{unknown}`, `POST /positions/{unknown}/close` |
| 409 | Conflict (e.g. position already closed) | `POST /positions/{id}/close` |
| 422 | Type mismatch on settings PUT | `PUT /settings/{key}` |
| 500 | Backend error (uncaught exception, DB unreachable) | all |
| 503 | Risk manager not initialised (backend still booting) | `POST /positions/.../close` |

## See also

- Architecture + data flow → [`ARCHITECTURE.md`](ARCHITECTURE.md)
- Test patterns + coverage → [`TESTING.md`](TESTING.md)
- Library choices → [`DEPENDENCIES.md`](DEPENDENCIES.md)
