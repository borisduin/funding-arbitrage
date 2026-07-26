# Funding-Arb Runbook

Operational guide for taking the funding-rate bot from DRY_RUN to LIVE
mainnet trading. Read this end-to-end before flipping `DRY_RUN=false`.

## TL;DR

```bash
# 1. Verify the system is healthy
docker compose ps
curl http://localhost:8000/health

# 2. Get exchange testnet API keys
#    (binance, bybit, okx, kucoin, kraken, hyperliquid)
#    Each exchange has a separate "Testnet" section in account settings.
#    IMPORTANT: enable "Futures" permissions, DISABLE withdrawals.

# 3. Add keys to backend/.env
cat >> backend/.env <<EOF
LIVE_TRADING=testnet
BINANCE_API_KEY=...
BINANCE_SECRET=...
BYBIT_API_KEY=...
BYBIT_SECRET=...
OKX_API_KEY=...
OKX_SECRET=...
OKX_PASSPHRASE=...
KUCOIN_API_KEY=...
KUCOIN_SECRET=...
KUCOIN_PASSPHRASE=...
HYPERLIQUID_PRIVATE_KEY=...   # 0x... raw hex
ALERTS_WEBHOOK_URL=https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<ID>
EOF

# 4. Rebuild + restart
docker compose build backend
docker compose up -d backend

# 5. Verify sandbox mode is active
docker logs arbitrage-backend | grep -i "sandbox\|live_trading"

# 6. Let it run 48h on testnet. Watch:
#    - /positions for live funding_collected
#    - /bot/status for state
#    - /positions/{id}/close for manual close if needed
#    - /positions/history for closed Trade PnL

# 7. When confident, flip to mainnet
sed -i 's/^LIVE_TRADING=.*/LIVE_TRADING=mainnet/' backend/.env
sed -i 's/^DRY_RUN=.*/DRY_RUN=false/' backend/.env   # requires Boris explicit OK
docker compose build backend && docker compose up -d backend
```

## Pre-flight checklist

### 1. System health

```bash
docker ps --format 'table {{.Names}}\t{{.Status}}' | grep arbitrage
curl -sS http://localhost:8000/health | jq
# Expected: {"status":"ok","env":"development","dry_run":"True","version":"0.1.0"}
```

### 2. Settings audit (DB-backed hot-reload)

```bash
docker exec arbitrage-backend python -c "
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy import text
async def main():
    e = create_async_engine('postgresql+asyncpg://arbitrage:arbitrage@postgres:5432/arbitrage')
    async with e.connect() as c:
        rows = await c.execute(text(\"SELECT key, value, category FROM app_settings WHERE category IN ('risk','monitor') ORDER BY category, key\"))
        for r in rows: print(f'{r[2]:8s} {r[0]:30s} = {r[1]}')
    await e.dispose()
asyncio.run(main())
"
```

Verify the limits match what you want:

| Setting | Default | Purpose |
|---|---|---|
| MAX_DRAWDOWN_PCT | 15.0 | Halt if equity drops >15% from peak |
| MAX_DAILY_LOSS_PCT | 2.0 | Halt if today's PnL < -2% |
| MAX_CONSECUTIVE_LOSSES | 2 | Halt after 2 losses in a row |
| MAX_TRADES_PER_DAY | 4 | Hard cap on entries per day |
| MAX_ENTRIES_PER_FUNDING | 2 | Max entries per funding interval |
| RISK_PER_TRADE_PCT | 1.0 | Position size as % of equity |
| MONITOR_MAX_HOLD_HOURS | 168.0 | Safety-net close after 7 days |
| MONITOR_SPREAD_NORMALISED_RATIO | 0.5 | Close when basis < 50% of entry |
| MONITOR_ATR_SL_MULT | 0.8 | STOP_LOSS = -0.8 × ATR(15m) × qty |
| MONITOR_ATR_TP_MULT | 0.4 | TAKE_PROFIT = 0.4 × ATR(15m) × qty |

To change at runtime:

```bash
curl -X PUT http://localhost:8000/settings/MONITOR_MAX_HOLD_HOURS \
  -H 'Content-Type: application/json' \
  -d '{"value": 24, "value_type": "float"}'
```

Caches invalidate after 5s. The next monitor tick will see the new value.

### 3. API key safety

For each exchange, in API management:

- [ ] Create a SEPARATE key for the bot (do not reuse your personal key)
- [ ] Permissions: enable "Futures" (or "Perpetuals"), DISABLE "Withdraw"
- [ ] IP whitelist: add `192.168.1.66` (server03) only
- [ ] For testnet, use the testnet endpoint -- ccxt's `setSandboxMode(True)` redirects automatically
- [ ] Set an alert on first login

### 4. Backups before LIVE

```bash
docker exec postgres pg_dump -U arbitrage arbitrage > /var/backups/arbitrage-$(date +%Y%m%d).sql
```

Schedule a cron to keep 30 days of daily dumps.

## Step-by-step: DRY_RUN to testnet

### Step 1: Get testnet keys

Binance testnet: <https://testnet.binancefuture.com>
Bybit testnet: <https://testnet.bybit.com>
OKX demo: <https://www.okx.com/demo-trading>
KuCoin sandbox: <https://sandbox.kucoin.com>
Hyperliquid testnet: <https://app.hyperliquid-testnet.xyz>

### Step 2: Configure `.env`

```env
DRY_RUN=false
LIVE_TRADING=testnet
BINANCE_API_KEY=...
BINANCE_SECRET=...
BYBIT_API_KEY=...
BYBIT_SECRET=...
OKX_API_KEY=...
OKX_SECRET=...
OKX_PASSPHRASE=...
KUCOIN_API_KEY=...
KUCOIN_SECRET=...
KUCOIN_PASSPHRASE=...
HYPERLIQUID_PRIVATE_KEY=0x...
ALERTS_WEBHOOK_URL=https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<ID>
```

### Step 3: Verify sandbox mode is active

After restart, check the log:

```bash
docker logs arbitrage-backend | grep -iE "sandbox|live_trading|live.placed"
```

Look for `set_sandbox_mode=True` confirmation from each venue.

### Step 4: Watch a few positions

The bot will start placing real orders on the testnet exchange. Each
fill opens a `Position` row visible at:

```bash
curl -sS http://localhost:8000/positions | jq
```

Live `funding_collected` and `unrealized_pnl` are persisted to the DB
every `MONITOR_PERSIST_TICKS` ticks (default 2, so once per minute).

### Step 5: Test the manual controls

```bash
# Pause the bot (scanner+executor halt, monitor still runs)
curl -X POST http://localhost:8000/bot/pause \
  -H 'Content-Type: application/json' \
  -d '{"reason":"manual test", "paused_by":"boris"}'

# Status
curl -sS http://localhost:8000/bot/status | jq

# Resume
curl -X POST http://localhost:8000/bot/resume

# Manual close of one position
curl -X POST http://localhost:8000/positions/{id}/close \
  -H 'Content-Type: application/json' \
  -d '{"reason":"manual test"}'
```

### Step 6: Let it soak

Run for at least 48h on testnet. Verify:

- Orders fill on both legs (no partial fills left dangling)
- The reconciler (`exchange_reconciler.py`) keeps the DB in sync
- Position monitor closes at SL/TP as expected
- Risk gates fire (R5: max 4/day, R8: max 2 per funding interval)
- Daily PnL settles within -2% halt

### Step 7: Test the kill switch

```bash
# Halt via risk_state update (next tick will read it and respect it)
docker exec arbitrage-backend python -c "
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy import text
async def main():
    e = create_async_engine('postgresql+asyncpg://arbitrage:arbitrage@postgres:5432/arbitrage')
    async with e.begin() as c:
        await c.execute(text(\"UPDATE risk_state SET consecutive_losses = 99 WHERE id = 1\"))
    await e.dispose()
asyncio.run(main())
"
# The next funding_bot.tick should be rejected by R5 (consecutive losses).
```

Verify the bot halts:

```bash
docker logs arbitrage-backend --since 1m | grep -E "risk.rejected|halt"
```

Restore after the test:

```bash
docker exec arbitrage-backend python -m scripts.clean_db --yes --include-risk-state
```

## Step-by-step: testnet to mainnet

### Prerequisites

- 48h+ of clean testnet run
- Zero exchange errors in logs (`grep "live.error" arbitrage-backend`)
- Reconciler reports `0 drift` consistently
- Telegram alerts arrive (or another webhook confirmed)

### Promotion

```bash
# 1. Edit backend/.env
sed -i 's/^LIVE_TRADING=.*/LIVE_TRADING=mainnet/' backend/.env

# 2. REPLACE testnet keys with mainnet keys (use a fresh key, IP-whitelisted)

# 3. REBUILD the image (the new keys bake into the image)
docker compose build backend

# 4. RECREATE the container
docker compose up -d backend

# 5. VERIFY sandbox mode is OFF
docker logs arbitrage-backend | grep -i sandbox
# Expected: no "set_sandbox_mode" line, or "sandbox=False"

# 6. The bot starts placing real orders on real money
```

### First-hour monitor

Watch these every 5 minutes for the first hour:

```bash
# Bot state
curl -sS http://localhost:8000/bot/status | jq

# Open positions (should be 0-2)
curl -sS http://localhost:8000/positions | jq

# Recent closes (any unexpected ones?)
curl -sS "http://localhost:8000/positions/history?limit=10" | jq

# Tail the log for errors
docker logs -f arbitrage-backend 2>&1 | grep -E "live\.|reconciler|funding_bot" | head -50
```

### Rollback

If something goes wrong, the fastest kill switch:

```bash
# 1. Pause immediately
curl -X POST http://localhost:8000/bot/pause \
  -H 'Content-Type: application/json' \
  -d '{"reason":"emergency rollback", "paused_by":"boris"}'

# 2. Manually close any open positions
curl -X POST http://localhost:8000/positions/{id}/close \
  -H 'Content-Type: application/json' \
  -d '{"reason":"emergency rollback"}'

# 3. OR: revoke the API keys on each exchange (slowest but most thorough)
```

## Risk gates (R1-R9, R3 from SOUL)

| # | Rule | Setting | Default |
|---|---|---|---|
| R1 | DRY_RUN default | env `DRY_RUN` | `true` |
| R2 | Position size | `RISK_PER_TRADE_PCT` | 1% of equity |
| R3 | STOP_LOSS | `MONITOR_ATR_SL_MULT` | -0.8 × ATR(15m) × qty |
| R3 | TAKE_PROFIT | `MONITOR_ATR_TP_MULT` | 0.4 × ATR(15m) × qty |
| R4 | Daily loss halt | `MAX_DAILY_LOSS_PCT` | -2% |
| R5 | Consecutive loss halt | `MAX_CONSECUTIVE_LOSSES` | 2 |
| R6 | Drawdown halt | `MAX_DRAWDOWN_PCT` | -15% from peak |
| R7 | Trades per day | `MAX_TRADES_PER_DAY` | 4 |
| R8 | Entries per funding | `MAX_ENTRIES_PER_FUNDING` | 2 |
| R9 | Emergency spread widening | monitor exit rule 3 | basis < 50% entry |

## On-call

The alerts module fires to `ALERTS_WEBHOOK_URL` on:

- `trade_opened` -- new position opened (with asset, position_id)
- `trade_closed` -- position closed (with PnL, reason, hold duration)
- `risk_halt` -- risk gate triggered

Default sink is the structlog stream (no env var set). Configure the
webhook before going live.

## Disaster recovery

The DB is the single source of truth. To recover from a corrupt DB:

```bash
# 1. Stop the bot
docker compose stop backend

# 2. Drop and recreate
docker exec postgres dropdb arbitrage -U arbitrage
docker exec postgres createdb arbitrage -U arbitrage

# 3. Run migrations
docker compose run --rm backend alembic upgrade head

# 4. Restart
docker compose up -d backend
```

To restore from a backup:

```bash
docker exec -i postgres psql -U arbitrage arbitrage < /var/backups/arbitrage-20260724.sql
```

## Common questions

**Q: Can I run with DRY_RUN=true AND testnet keys?**
Yes. With `DRY_RUN=true`, the paper executor runs regardless of keys.
With `DRY_RUN=false` and `LIVE_TRADING=testnet`, the live executor
runs against the testnet endpoint.

**Q: How do I know the bot is in sandbox mode?**
Look for the structlog event `set_sandbox_mode` after the first
placement. Or `grep sandbox docker logs arbitrage-backend`.

**Q: Can I change the risk limits at runtime?**
Yes. The limits live in `app_settings` and the bot reads them every
tick. Use the `PUT /settings/{key}` endpoint or the SQL:

```bash
docker exec arbitrage-backend python -c "
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy import text
async def main():
    e = create_async_engine('postgresql+asyncpg://arbitrage:arbitrage@postgres:5432/arbitrage')
    async with e.begin() as c:
        await c.execute(text(\"UPDATE app_settings SET value = '0.5' WHERE key = 'MAX_DAILY_LOSS_PCT'\"))
    await e.dispose()
asyncio.run(main())
"
```

**Q: Why are my positions not being placed?**
Check the filter chain. The bot enforces `SCANNER_MIN_SPREAD_PCT=5.0`
and `SCANNER_MIN_NET_APR_PCT=10.0` (defaults). Most opportunities are
filtered out by these. Loosen the filters or wait for a higher-spread
market.

**Q: How do I close all positions?**
Use the cleanup script:

```bash
# Closes positions and clears the bot state but keeps the bot running
# (the bot will open new ones on the next tick).
docker exec arbitrage-backend python -m scripts.clean_db --yes
```

**Q: My keys are not being read. What do I check?**
1. `docker exec arbitrage-backend env | grep -E "API_KEY|SECRET|PASSPHRASE"`
2. The env var names are uppercase of the ccxt id: `BINANCE_API_KEY`, `BYBIT_API_KEY`, etc.
3. For OKX and KuCoin, you also need `OKX_PASSPHRASE` and `KUCOIN_PASSPHRASE`.
4. Hyperliquid uses `HYPERLIQUID_PRIVATE_KEY` (raw 0x hex, not an API key).
