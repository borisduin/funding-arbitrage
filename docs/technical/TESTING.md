# Testing

## Quick reference

```bash
# Full test suite (from server03, the only host with Docker + Python 3.11)
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm backend pytest tests/ -q'

# Fast subset (lint + unit tests, no rebuild)
ssh borisduin@server03 'cd <project> && \
  bash backend/scripts/ci.sh fast'

# Full local CI (lint + test + docker image build)
ssh borisduin@server03 'cd <project> && \
  bash backend/scripts/ci.sh'

# One file, verbose
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm backend pytest tests/unit/test_risk_manager.py -v'

# One test, with stdout
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm backend pytest tests/unit/test_risk_manager.py::test_rejects_when_drawdown_exceeded -v -s'
```

> **From Hermes**: bare `pytest` does NOT work because Hermes does
> not have Docker. The `hermes` profile also blocks non-localhost
> curl, so you can't probe a backend running on server03 without
> SSH. Always issue pytest via `ssh borisduin@server03 ...`.
> See `arbitraje-server-topology` skill.

## Layout

```
backend/tests/
  conftest.py                # pytest-asyncio mode=STRICT
  unit/
    conftest.py              # snapshot() helper + config fixture
    test_*.py                # one file per app module
  integration/               # testnet hooks (planned, see PENDING.md)
```

## Conventions

### File / fixture name

One test file per `app/` module:
- `app/risk/risk_manager.py` → `tests/unit/test_risk_manager.py`
- `app/services/scanner.py` → `tests/unit/test_scanner.py`

A test file holds:
- Unit tests for the module's public API.
- At most one `pytest.fixture` per file (a constructor of a
  typical input). More shared fixtures go in `tests/unit/conftest.py`.
- Edge cases (`_wipe`, `_zero`) for stateful tests, marked with
  `autouse=True` to run around every test in the file.

### Mocks

- **`monkeypatch.setattr(module, "symbol", fake)`** for replacing
  imports at the call site.
- **`FakeClient` class** in test files that exercise I/O (e.g.
  `test_scanner.py`); the class exposes a `.registry` dict that
  the test populates per test case. The class is a drop-in
  replacement for `ExchangeClient`.
- **`MagicMock`** for per-method stubbing when the test only needs
  one or two methods to behave differently. Never mock
  `db.session_factory` — use the real DB with a test schema.

### Async

- `pytest-asyncio==0.25.0` with `mode="STRICT"`. Every async test
  MUST be marked `@pytest.mark.asyncio` OR the file MUST set
  `pytestmark = pytest.mark.asyncio` at module level.
- `tests/conftest.py` declares `pytest_plugins = ["pytest_asyncio"]`
  and pins the event loop fixture (deprecated path; see PENDING.md).

### Domain

- Use the `snapshot()` helper from `tests/unit/conftest.py` to
  build a `FundingSnapshot` with sane defaults:
  ```python
  snap = snapshot("binanceusdm", apr=5.0)
  # or for a non-BTC asset:
  snap = snapshot("okx", base="ETH", apr=10.0)
  ```
- For a `ScanConfig`, use the `config` fixture (default
  `min_volume=0.0` so volume filtering is opt-in per test).

## Coverage strategy

`ci.sh` runs `pytest --cov=app --cov-report=term-missing`. The
threshold is **70%** overall; specific hot-path modules
(`app/risk/risk_manager.py`, `app/core/arbitrage.py`,
`app/services/funding_bot.py`) have higher targets because they
are safety-critical.

Modules with low coverage today (see PENDING.md):
- `app/services/funding_service.py` (0%) — stub, not implemented.
- `app/services/live_providers.py` (32%) — per-venue live
  providers, exercised in testnet only.
- `app/services/orderbook_stream.py` (51%) — WS feed; tested
  with a fake.
- `app/services/tri_scanner.py` (64%) — the detector itself is
  pure; the glue to the stream is covered indirectly.

## How to write a new test

1. Pick the file: `tests/unit/test_<module>.py`. If the file
   doesn't exist, create it with the standard header:
   ```python
   """Tests for <module>.

   <what each test verifies>
   """
   from __future__ import annotations
   ```
2. Add a `pytest.fixture` for the typical input (the constructor
   of the SUT). Mark it with the right scope (default function).
3. Add the test, named `test_<verb>_<expected_outcome>`. Avoid
   `test_<number>` — it stops being descriptive after 5 tests.
4. Run: `pytest tests/unit/test_<file>.py -v --tb=short`.
5. If you break a sibling, run the BOTH files together:
   `pytest tests/unit/test_<file>.py tests/unit/test_<neighbour>.py -v`.
6. NEVER run the full suite as part of writing one test (per the
   SOUL.md hard rule; the full battery fires at end-of-letter).

## Mocking the exchange (no network)

```python
import app.core.scanner as scanner_mod
from app.core.exchanges import ExchangeError, Instrument

class FakeClient:
    registry: dict = {}

    def __init__(self, exchange_id: str):
        spec = self.registry[exchange_id]
        if spec.get("connect_error"):
            raise ExchangeError("cannot connect")
        self._instruments = spec.get("instruments", [])
        self._snapshots = spec.get("snapshots", [])

    def list_instruments(self):
        return self._instruments

    def fetch_snapshots(self, instruments):
        wanted = {i.symbol for i in instruments}
        return [s for s in self._snapshots if s.symbol in wanted]


def test_scan_happy_path(monkeypatch):
    FakeClient.registry = {
        "okx": {"instruments": [...], "snapshots": [snapshot(...)]},
        "bybit": {"instruments": [...], "snapshots": [snapshot(...)]},
    }
    monkeypatch.setattr(scanner_mod, "ExchangeClient", FakeClient)

    result = scanner_mod.scan(ScanConfig(exchanges=("okx", "bybit")))
    assert len(result.opportunities) == 1
```

## Mocking the DB (in-process)

For tests that touch Postgres (the risk_state repository, the
executor, the position monitor), we use the **real DB** with a
test schema, not SQLite. Reason: `risk_state` uses a PG-specific
`UPDATE ... RETURNING version` pattern that SQLite doesn't support
cleanly.

The autouse `_wipe_risk_state` fixture in
`tests/unit/test_risk_state_repository.py` runs around every
test in that file and deletes the singleton row before AND after
each test. This pattern is the canonical way to test a singleton
table.

## End-to-end smoke

`backend/scripts/smoke_binance_mainnet.py` is a manual integration
probe — it signs in to Binance, fetches funding rates, and prints
them. NOT run in CI. See
[the runbook](../../docs/RUNBOOK.md) for when to run it.

## CI

`.github/workflows/ci.yml` mirrors `bash backend/scripts/ci.sh`.
It runs on every PR:

1. `ruff check app/ tests/`
2. `pytest tests/ --cov=app --cov-fail-under=70`
3. `docker compose build backend` (smoke test the image builds)

## When the test suite fails in CI but passes locally

The most common cause: stale image. The `docker-compose.yml`
(prod) COPYs the source at build time, so a fresh image is needed
whenever `.py` files change. The fix in CI: rebuild on every PR.

Locally: `docker compose build backend && docker compose run --rm
backend pytest tests/`. Or use the dev compose for hot-reload:
`docker compose -f docker-compose.dev.yml run --rm backend pytest
tests/unit/test_X.py`.

## See also

- Architecture + module map → [`ARCHITECTURE.md`](ARCHITECTURE.md)
- Library choices → [`DEPENDENCIES.md`](DEPENDENCIES.md)
- The SOUL.md hard rule: full battery at end-of-letter, NOT per
  subphase digit.
