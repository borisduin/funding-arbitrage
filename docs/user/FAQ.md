# FAQ + Troubleshooting

## General

### Why is `DRY_RUN=true` the default?

Two reasons: (a) we want every operator's first 24 h to be on paper, and
(b) every code change that affects execution MUST be verified in
DRY_RUN first. `DRY_RUN` is checked in three places: the risk gate
(`/orders/execute` returns 403 when true in some paths), the live
executor (no `ccxt.create_order` is called), and the backtest viewer.
Live mode requires explicit operator confirmation.

### Can I run this without Docker?

Yes, but it is not supported. You would need to install Python 3.11,
the `requirements.txt` deps, run a local Postgres + Redis, and start
`uvicorn app.main:app`. The startup is non-trivial because the lifespan
spawns the scanners as background tasks — use the dockerised form
unless you know why you need bare metal.

### Where does the project live?

The source tree is at
`/home/borisduin/docker/sandbox/workspace/arbitraje/funding-arbitrage`.
The same path exists on `server02` and `server03` (NFS-mounted from
server03's disk) so all hosts see the same files.

## Operational

### `curl http://localhost:8000/health` from Hermes times out

Hermes has a profile-level safety guard that blocks non-localhost
outbound HTTP. SSH to server03 first, then curl localhost there:

```bash
ssh borisduin@server03 'curl -fsS http://localhost:8000/health'
```

See `arbitraje-server-topology` skill for the full 4-host mental model.

### `docker compose build` fails on Hermes

You ran it from the wrong host. Hermes does not have a Docker daemon.
Always:

```bash
ssh borisduin@server03 'cd <project> && docker compose build backend'
```

### Tests pass locally but the live `/positions` still returns stale data

The `docker-compose.yml` (prod) COPYs the source at build time. The
running container has the OLD image. Switch to the dev compose for
fast iteration, or rebuild prod:

```bash
ssh borisduin@server03 'cd <project> && \
  docker compose -f docker-compose.dev.yml up'   # hot-reload

# OR for prod:
ssh borisduin@server03 'cd <project> && \
  docker compose build backend && docker compose up -d backend'
```

### The bot is `paused` and won't resume

Check `/bot/status` first to see why. Common causes:

- `RISK_PER_TRADE_PCT` exhausted (equity == 0 or `current_equity` < min order size).
- All opportunities blocked by the risk gate (look at the `RISK_EVALUATIONS_TOTAL{reason="..."}` counter in `/metrics`).
- DB pool exhausted (`PoolError: QueuePool limit reached` in the logs) — usually means an async task leaked a transaction.

To force-resume: `POST /bot/resume` ignores the halt state but does NOT
override the risk gate. Live orders can still be rejected by the gate
even when the bot is "running".

### `risk_state.trades_today` stuck at 4 / 2 even after a new day

The reset is UTC-midnight. If you start the bot mid-day and never let
it run past midnight, the daily counters are never zeroed. To force
reset:

```sql
UPDATE risk_state SET trades_today = 0, pnl_pct_today = 0,
    entries_this_funding_interval = 0,
    today = CURRENT_DATE, consecutive_losses = 0
WHERE id = 1;
```

This is documented and intentional — a half-day reset would mask real
risk exposure.

### "Snapshot() got an unexpected keyword argument 'base'"

You are running a stale image. The `tests/unit/conftest.py` helper
gained `base` and `symbol_override` parameters recently. Rebuild:

```bash
ssh borisduin@server03 'cd <project> && docker compose build backend'
```

## Errors

### `sqlalchemy.exc.OperationalError: connection refused`

The backend can't reach Postgres. Either:

- The `postgres` container is not on the `infra_global` network. Verify with `docker network inspect infra_global`.
- The DB is down. `docker ps` on server02.
- `POSTGRES_HOST` does not resolve inside the container. Test with `docker compose exec backend nslookup postgres`.

### `cryptography.fernet.InvalidToken` on every startup

Your `FERNET_MASTER_KEY` is invalid or was rotated. Re-generate:

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Paste into `backend/.env`. NOTE: rotating the key invalidates ALL
encrypted vault entries — every API key has to be re-entered. This is
by design (key rotation = re-issue).

### `RuntimeError: Form data requires "python-multipart"`

Missing optional dep. Reinstall:

```bash
ssh borisduin@server03 'cd <project> && \
  docker compose exec backend pip install python-multipart==0.0.20'
```

(or rebuild — `python-multipart` is in `requirements.txt`).

## Risk gate

### The bot keeps rejecting everything with "drawdown 15.00% >= max 15.00%"

Drawdown is computed from `peak_equity` and `current_equity`. If
`peak_equity` was set to an incorrect number (e.g. before a wire
transfer) the drawdown will be inflated. Reset:

```sql
UPDATE risk_state SET peak_equity = current_equity, drawdown_pct = 0 WHERE id = 1;
```

Or via the API: `PUT /settings/RISK_RESET_DRAWDOWN` with value
`"true"` (this is a planned endpoint; for now, manual SQL is the
only path).

### "Trades today 4 >= 4" — I have 5+ opportunities, why no fills?

`MAX_TRADES_PER_DAY=4` is the BrokeBot default. The exchange orderbook
may have moved or the opportunities may have been filtered by the
spread/volume gates. Increase via `PUT /settings/MAX_TRADES_PER_DAY`
for one-off scaling, but do NOT do this without understanding the
risk: each additional trade is a separate bet against the daily-loss
cap.

## Triangular

### "No cycles detected" but the markets look weird

Three likely causes:

1. **Spread < `TRIANGULAR_MIN_EDGE_BPS`** (default 30 bps = 0.3%):
   the edge is too small to clear fees. Tighten the fee assumption in
   `TRIANGULAR_FEE_BPS` (default 10) if you have a maker-rebate tier.
2. **Universe too narrow**: `universe` is built from the top-volume
   pairs on each venue. Add more via the per-venue config (Fase 8.2
   roadmap).
3. **WS feed stale**: the L2 top-of-book is refreshed every 5 s; the
   "edge" we detect is from the L1 mid, not a full walk. Triangular
   edges close in milliseconds in production — the bot WILL miss
   most of them. This is a known limitation; Fase 9 roadmap adds a
   colocated WS feed for hot pairs.

### Triangular scanner hangs in `warmup` forever

The orderbook stream never received data from the venue. The most
common cause is an API key issue: the WS auth is checked on the first
handshake, and the connection drops silently. Check
`docker compose logs tri-scanner | grep "auth"` and verify the
`apiKey` + `secret` are valid for the venue.

## Performance

### The frontend dashboard is laggy

Three things to check:

1. **WS reconnect storm**: if the backend restarts and the frontend
   keeps reconnecting, the WS log will show many `recv` exceptions.
   The connection manager has a backoff (200ms → 5s) but the browser
   can still pin a CPU core on reconnect. Reload the page.
2. **Big scan history**: the dashboard loads the last 100
   opportunities. If the backtest viewer ran a long simulation, the
   `opportunity` table may be huge. Truncate old rows
   (`DELETE FROM opportunity WHERE ts < NOW() - INTERVAL '7 days'`).
3. **Vite dev proxy returns 500**: see `arbitraje-server-topology` §
   "Vite proxy returns 500 `getaddrinfo EAI_AGAIN`" — the proxy
   hostname in `vite.config.ts` must match the dev compose service
   name (`backend` or `arbitrage-backend-dev`), not the prod one.

## Getting more help

- Operational runbook: [`/docs/RUNBOOK.md`](../../docs/RUNBOOK.md) (legacy
  in-flight doc, see Fase 8.6+ for the new one).
- Architecture questions: [`../technical/ARCHITECTURE.md`](../technical/ARCHITECTURE.md).
- API contracts: [`../technical/API.md`](../technical/API.md).
- Skills (Hermes workflow): `arbitraje-server-topology`,
  `arbitraje-runtime-ops`, `headroom-tool (Path D)`.
