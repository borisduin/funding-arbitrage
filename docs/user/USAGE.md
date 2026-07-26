# Usage Guide

Step-by-step for every operational flow. All commands assume you are
running on a host that can reach the backend (use `ssh borisduin@server03`
if you are on Hermes, since the local hermes profile blocks non-localhost
HTTP).

## 1. Health + ops endpoints

```bash
# Health (liveness/readiness, no DB required)
curl -fsS http://localhost:8000/health

# List enabled exchanges
curl -fsS http://localhost:8000/exchanges

# Prometheus metrics scrape
curl -fsS http://localhost:8000/metrics
```

`/health` returns the app version, env, and `dry_run` flag — useful for
the docker-compose healthcheck and external load balancers.

## 2. Reading live data

```bash
# Last N detected funding-rate opportunities
curl -fsS 'http://localhost:8000/opportunities?limit=20'

# Just the latest one
curl -fsS http://localhost:8000/opportunities/latest

# All open positions
curl -fsS http://localhost:8000/positions

# Closed-position history
curl -fsS http://localhost:8000/positions/history

# Mark + last price for a specific pair on two venues
curl -fsS 'http://localhost:8000/mark-prices?long_venue=binanceusdm&short_venue=bybit&symbol=BTC/USDT:USDT'
```

## 3. The funding-rate bot

The funding-rate bot lives in the backend lifespan (spawned when
`BOT_ENABLED=true`). It runs three sub-tasks:

1. `funding-bot` — every `SCANNER_INTERVAL_SECONDS` (default 60 s), scan
   exchanges, evaluate against the risk gate, persist qualifying
   opportunities.
2. `position-monitor` — every `POSITION_MONITOR_INTERVAL_SECONDS` (30 s),
   check open positions against the stop / take-profit / funding-window
   rules, auto-close those that breach.
3. `exchange-reconciler` — every `RECONCILER_INTERVAL_SECONDS` (30 s),
   pull the exchange's order book for the last N orders and reconcile
   any drift between local state and the exchange.

Control endpoints (all require an internal token or session cookie):

```bash
# Pause the bot
curl -fsS -X POST http://localhost:8000/bot/pause

# Resume
curl -fsS -X POST http://localhost:8000/bot/resume

# Current state
curl -fsS http://localhost:8000/bot/status
```

## 4. Triangular scanner

The triangular scanner is a separate pipeline (Fase 8.0+). It is
inherently faster and one-shot per cycle (no per-funding-interval
carrry), so it has its own settings + lifecycle.

```bash
# One scan tick
docker compose run --rm tri-scanner

# Daemon mode (loop forever)
docker compose run --rm tri-scanner --loop
# or
TRI_SCANNER_LOOP=true docker compose run --rm tri-scanner
```

Cycles are detected and persisted to Postgres with status `NEW`.
When `TRIANGULAR_AUTO_EXECUTE=true` (default `false`), the daemon
executes the cycles that pass the risk gate. Otherwise, you execute
manually from the dashboard or via API:

```bash
curl -fsS -X POST http://localhost:8000/triangular/cycles/<cycle_id>/execute \
     -H 'Content-Type: application/json' \
     -d '{"confirmation": "CONFIRM"}'
```

## 5. Manual order entry (DRY_RUN only)

The manual flow goes through `POST /orders/preview` then
`POST /orders/execute`:

```bash
# 1. Preview (does NOT touch the DB)
curl -fsS -X POST http://localhost:8000/orders/preview \
     -H 'Content-Type: application/json' \
     -d '{
       "opportunity_id": "...",
       "asset": "BTC",
       "entry_price_long": 65000,
       "entry_price_short": 65010
     }'
# Response: { "approved": true, "suggested_size_usd": 0.25, ... }

# 2. Execute (requires literal "CONFIRM" + DRY_RUN=true)
curl -fsS -X POST http://localhost:8000/orders/execute \
     -H 'Content-Type: application/json' \
     -d '{
       "opportunity_id": "...",
       "asset": "BTC",
       "entry_price_long": 65000,
       "entry_price_short": 65010,
       "confirmation": "CONFIRM"
     }'
```

## 6. Closing a position

```bash
curl -fsS -X POST 'http://localhost:8000/positions/<position_id>/close' \
     -H 'Content-Type: application/json' \
     -d '{"reason": "manual_close"}'
```

The reconciler reads the realised PnL from the position row, updates the
`risk_state` table (equity, peak, drawdown, consecutive losses), and
fires the next funding-bot tick.

## 7. Hot-reloadable settings

Some settings can be changed at runtime without restarting the backend:

```bash
# Read a setting
curl -fsS http://localhost:8000/settings/MAX_TRADES_PER_DAY

# Update
curl -fsS -X PUT http://localhost:8000/settings/MAX_TRADES_PER_DAY \
     -H 'Content-Type: application/json' \
     -d '{"value": "6"}'

# Reload a single key from the DB into the in-process cache
curl -fsS -X POST http://localhost:8000/settings/MAX_TRADES_PER_DAY/reload

# Reload everything
curl -fsS -X POST http://localhost:8000/settings/reload-all
```

Audited via `GET /settings/{key}/history`.

## 8. WebSocket feeds

```bash
# Funding opportunities (pushed whenever the scanner commits a new one)
wscat -c ws://localhost:8000/opportunities

# Triangular cycles
wscat -c ws://localhost:8000/triangular-opportunities
```

Both feeds are backed by a Redis pub-sub channel
(`funding:opportunities` and `triangular:cycles`) and a per-process
`ConnectionManager` for the connected clients.

## 9. Going live

**Prerequisites** (the operator MUST do all of these):

1. Generate read-only API keys on every enabled exchange. WITHDRAWALS
   MUST BE DISABLED at the exchange level.
2. Encrypt each key with `FERNET_MASTER_KEY` and store via the vault
   API (see [API.md § Secrets vault](../technical/API.md#secrets-vault)).
3. Run the paper-trading pipeline for at least 24 h in DRY_RUN=true
   and verify the `risk_state` table in Postgres makes sense.
4. Set `DRY_RUN=false` in the live environment.
5. Set `LIVE_TRADING=mainnet` (the LiveExecutor defaults to
   `ccxt_sandbox` when this is unset, which routes to testnet for
   Binance/Bybit/OKX).
6. Restart the backend with the new env.

The first live session MUST be sized at 0.1× the paper-trading equity
and monitored end-to-end for at least 1 hour before any sizing
increase. The `RISK_PER_TRADE_PCT` is the cap, not the target — adjust
to 0.1% in the first session.

**To revert**: set `DRY_RUN=true` and `docker compose up -d backend`.
The change is hot — no rebuild needed.
