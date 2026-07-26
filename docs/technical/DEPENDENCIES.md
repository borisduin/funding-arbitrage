# Dependencies

Pinned versions are in `backend/requirements.txt`. This document
explains WHY each library is on the list, the risk of upgrading,
and the alternatives we considered.

## Web framework

### fastapi==0.115.6

Async-first, Pydantic-native, auto-OpenAPI. The `/docs` Swagger UI
is a freebie and saves us from writing a separate API explorer.

**Risk on upgrade**: FastAPI's middleware ordering has changed in
the 0.100+ series. We add the Prometheus middleware BEFORE the
routers and depend on the request being wrapped. Major version
upgrades can reorder lifecycle hooks.

**Alternatives considered**: Flask (no async, would force us to
write a WSGI→ASGI shim around ccxt), Starlette (no Pydantic).

### uvicorn[standard]==0.32.1

ASGI server. The `[standard]` extra pulls in `uvloop`, `httptools`,
and `watchfiles` for hot-reload in dev.

### python-multipart==0.0.20

Required for form data parsing (used by `/metrics` exporters that
POST results). Without it, FastAPI raises `RuntimeError: Form data
requires "python-multipart"` on import.

### websockets==13.1

Server + client WS. We use it both for the broadcast endpoint and
for the ccxt WebSocket fallback (some venues need raw WS instead
of ccxt's abstraction).

### httpx==0.27.2

Async HTTP client. We use it in tests (`TestClient` is httpx-based)
and for ad-hoc inter-service calls.

## Config

### pydantic==2.10.4 / pydantic-settings==2.7.1

Pydantic Settings reads `backend/.env` and validates types at
import time. We rely on validators to catch misconfigurations
before the lifespan starts.

**Risk on upgrade**: 2.x is a major rewrite from 1.x; the `.dict()`
method was renamed to `.model_dump()`. Pin to 2.x strictly.

### python-dotenv==1.0.1

Older dotenv loader, used by Alembic.

### click==8.1.8

CLI subcommands for the scanners (`run_scanner`, `run_tri_scanner`).

### pyyaml==6.0.2

YAML config for the per-venue fee table (Fase 4).

## Database (PostgreSQL async)

### sqlalchemy[asyncio]==2.0.36

2.0+ is required for the async ORM style (`AsyncSession`,
`async_sessionmaker`). The 1.x sync ORM is still in the codebase
for Alembic migrations, but the hot path is async.

### asyncpg==0.30.0

The async driver. Significantly faster than aiosqlite for the
workload (one-row writes, many concurrent reads). `pg_advisory_lock`
is not used; the `risk_state` table uses a version column for
optimistic locking instead.

### alembic==1.14.0

Migrations. Uses `psycopg2-binary` (sync) under the hood because
Alembic's offline mode is sync.

### psycopg2-binary==2.9.10

Sync PG driver for Alembic. The `binary` flavour is wheel-only
(no `libpq-dev` system dep).

## Cache / pub-sub

### redis[hiredis]==5.2.1

Async client with the C parser (`hiredis`). Used for:
- WS pub-sub: `funding:opportunities`, `triangular:cycles`.
- Settings cache (1 s TTL).
- Cross-process coordination (not heavily used yet).

## Exchange connectors

### ccxt==4.4.50

Unified CEX + DEX API. Pinned because:
- 4.5.x dropped `watchOrderBook` for derivatives. We don't use
  watchOrderBook today but the version-pinning is defensive.
- Major ccxt versions tend to break symbol normalisation.

**Risk on upgrade**: HIGH. We rely on `fetchFundingRate` (Binance
returns a dict per symbol), `fetchOpenOrders` (returns an array
that may include REJECTED status), and the per-venue quirks
(KuCoin requires `password` field; Kraken returns 24h volume in
`baseVolume` not `quoteVolume`). Test against every venue in
testnet before any bump.

### msgpack==1.1.0

Hyperliquid's binary protocol uses msgpack. Required for the
native SDK + low-latency path.

### hyperliquid-python-sdk==0.16.0

Optional Hyperliquid native SDK. Falls back to ccxt if not
installed (the `tri_live_connector.py` honours this).

## Risk + execution

### numpy==1.26.4

Used for the ATR(15m) calculation. Pin to <2.0 because 2.0 removed
the `np.float_` alias that some downstream libs still rely on.

### pandas==2.2.3

Equity curve + backtest stats.

## Logging / audit

### rich==13.9.4

Pretty CLI output (CryptoFundingArb style). Used by the `render`
module in dev. In prod, JSON logs are emitted instead.

### matplotlib==3.9.3

Scanner opportunity charts (CryptoFundingArb style). Used by
`/api/backtest/equity-curve` to render the PNG export.

### structlog==24.4.0

Structured JSON logs (BrokeBot style). We use `structlog.get_logger(__name__)`
everywhere; the stdlib `logging` interface is rejected by Logger._log
when kwargs are passed (recurring foot-gun — see the memory note).

## Security / secrets

### cryptography==44.0.0

Fernet for the API key vault. 44.0 is the last release before
the `PKCS7` deprecation; we don't use PKCS7, so 45+ is safe but
we've not needed to bump.

## Observability

### prometheus-client==0.21.1

`/metrics` scrape endpoint + counters/gauges/histograms. We use
the default registry; do not register a second one (double-count).

## Testing

### pytest==8.3.4

### pytest-asyncio==0.25.0

`mode=Mode.STRICT` is set in `tests/conftest.py`. The `event_loop`
fixture override in `test_risk_state_repository.py` is deprecated
(see [PENDING.md](../../PENDING.md)).

### pytest-cov==6.0.0

Coverage report. Required threshold: 70%. The Fase 6 PRs
established this; the post-Fase 8.6 commits are around 80%.

### aiosqlite==0.20.0

In-memory SQLite for async SQLAlchemy tests. The risk-state
repository tests use Postgres (via the dev DB), not SQLite, because
the `risk_state.version` column uses a PG-specific UPDATE...RETURNING
pattern.

## Code quality

### ruff==0.8.4

Lint + format. We pin 0.7.4 in `ci.sh` to match the version in
`requirements.txt` and avoid drift.

### mypy==1.13.0

Type-check. We don't run it in CI yet (see PENDING.md); the
runtime is the safety net for now. Mypy is in `requirements.txt`
for IDE integration.

## Notable NOT-included libraries

- **`numpy-financial`**: we compute break-even + Sharpe by hand.
  The library's XIRR is for human-readable dates; we work in
  funding intervals and don't need it.
- **`pandas-datareader`**: not needed; we use ccxt.
- **`fastapi-users`**: we don't have end-user auth; the only auth
  is internal-token or session cookie for the dashboard. Adding
  it would be premature.
- **`tenacity`**: we use plain `asyncio` retries in
  `live_executor.py` and `exchange_reconciler.py`. `tenacity`
  would add a dependency for ~30 lines of retry code.
- **`prometheus-fastapi-instrumentator`**: we wrote a tiny middleware
  ourselves (`app/api/metrics_middleware.py`) because we need
  custom label cardinality and the instrumentator doesn't expose
  enough hooks.

## How to add a new dependency

1. Check the dep tree size (`pip install --dry-run <pkg>`).
2. Pin to a minor version (`pkg==1.2.3`, not `>=1.2.3`).
3. Add to `backend/requirements.txt` with a one-line comment
   explaining WHY (the project convention).
4. Add to `DEPENDENCIES.md` here.
5. Run `docker compose build backend` — the COPY in the Dockerfile
   snapshots the requirements file, so a new dep needs a rebuild.
6. Run the full test suite via `bash backend/scripts/ci.sh fast`.
