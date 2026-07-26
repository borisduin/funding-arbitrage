# Funding Arbitrage — User Guide

Crypto funding-rate + triangular arbitrage tool. Self-hosted, paper-trading
by default, with optional live mode under explicit operator confirmation.

## What it does

The tool runs two complementary scanners continuously:

1. **Funding-rate scanner** — detects delta-neutral spreads between two
   derivative venues for the same asset (e.g. long ETH on Bybit, short
   ETH on Binance, harvest the funding-rate differential).
2. **Triangular scanner** — detects one-shot 3-leg cycles on a single
   venue where the product of bid/ask prices does not equal 1, capturing
   the edge before it closes.

Both scanners feed a single risk gate (BrokeBot-style ATR sizing, daily
halt, drawdown halt, consecutive-loss halt) and an execution layer that
defaults to paper trading.

## Quickstart

### 1. Prerequisites

- Docker (Engine 24+) and Docker Compose v2
- A reachable PostgreSQL 14+ instance (the project ships dockerised on
  `infra_global` on `server02`)
- A reachable Redis 5+ instance (same network, `server03`)
- 2 GB RAM minimum for the backend container

### 2. Clone + configure

```bash
cd /home/borisduin/docker/sandbox/workspace/arbitraje/funding-arbitrage
cp backend/.env.example backend/.env
# Generate a Fernet master key for the API-key vault:
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Paste the output into backend/.env as FERNET_MASTER_KEY=...
```

### 3. Build + start

```bash
ssh borisduin@server03 'cd <project> && docker compose build backend'
ssh borisduin@server03 'cd <project> && docker compose up -d backend'
```

The backend runs on `http://<server03>:8000`. Wait for the healthcheck
to pass (default 10 s) before continuing.

### 4. Apply migrations

```bash
ssh borisduin@server03 'cd <project> && \
  docker compose exec backend alembic upgrade head'
```

### 5. Smoke-test

```bash
# From server03 (Hermes blocks non-localhost curl):
ssh borisduin@server03 'curl -fsS http://localhost:8000/health'
# Expected: {"status":"ok","env":"development","dry_run":"True",...}
```

### 6. Run the scanners (one-shot, DRY_RUN)

```bash
# Funding-rate scanner:
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm scanner'

# Triangular scanner:
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm tri-scanner'
```

In `BOT_ENABLED=true` (default), the backend lifespan spawns both
scanners + the position monitor + the exchange reconciler as background
tasks. One-shot runs are for manual inspection or quick smoke tests.

## Safety defaults

| Setting | Default | Why |
|---|---|---|
| `DRY_RUN` | `true` | Every order is paper. Live mode requires explicit operator confirmation AND setting `DRY_RUN=false` in the environment. |
| `RISK_PER_TRADE_PCT` | `1.0` | Risk 1% of equity per trade (BrokeBot default). |
| `MAX_DAILY_LOSS_PCT` | `2.0` | Halt after -2% daily PnL. |
| `MAX_DRAWDOWN_PCT` | `15.0` | Halt after -15% drawdown from peak. |
| `MAX_CONSECUTIVE_LOSSES` | `2` | Halt after 2 losses in a row. |
| `MAX_TRADES_PER_DAY` | `4` | Hard cap per UTC day. |
| `MAX_ENTRIES_PER_FUNDING` | `2` | Max 2 entries per funding interval (8h for Binance/Bybit/OKX). |
| API keys | read-only | Live API keys are encrypted at rest with Fernet (`FERNET_MASTER_KEY`). Withdrawals are never enabled. |

**To go live**: see `docs/user/USAGE.md` § "Going live".

## Where to go next

- Step-by-step usage of every feature → [USAGE.md](USAGE.md)
- Common questions + troubleshooting → [FAQ.md](FAQ.md)
- Architecture, decisions, contracts → [`../technical/ARCHITECTURE.md`](../technical/ARCHITECTURE.md)
- REST + WebSocket API reference → [`../technical/API.md`](../technical/API.md)
- How to run the test suite → [`../technical/TESTING.md`](../technical/TESTING.md)
