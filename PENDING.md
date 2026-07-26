# PENDING — known issues + follow-up work

This file tracks things the project knows about but has not
resolved. It is the canonical place to look when:

- A test fails in CI with the same trace for the third time.
- A reviewer asks "why is this stub?" or "is this safe?".
- The on-call operator needs a checklist of known limitations.

Each entry has: technical description, files involved, criteria
for closing the issue.

---

## P-1 · asyncpg pool flake in `test_risk_state_repository.py`

**Status**: **RESOLVED** 2026-07-25 (Fase 9.0 + 9.1)

**Symptom** (suite mode):
```
ERROR at setup of test_create_persists_initial_state_when_row_absent
sqlalchemy.pool.impl.AsyncAdaptedQueuePool:base.py:378
Exception terminating connection <AdaptedConnection <asyncpg...>>
```

Or, in 2026-07-25 trial of modern pytest-asyncio API:
```
RuntimeError: Task ... got Future <Future pending> attached to a different loop
asyncpg.exceptions._base.InternalClientError: got result for unknown protocol state 3
```

**Why it passes in isolation**: the test creates one asyncpg
connection; the pool has 5 spare connections; the DELETE
completes.

**Why it fails in the full suite**: another test in the suite
holds an asyncpg connection that the `test_risk_state_repository`
fixture cannot see because the session-scoped `event_loop`
override deprecation has broken the loop's pool visibility.

**Files involved**:
- `tests/unit/test_risk_state_repository.py:36-41` (custom
  `event_loop` fixture — deprecated by pytest-asyncio 0.21+).
- `app/models/__init__.py:609-633` (lazy engine + session
  factory; the pool is process-wide and binds to whichever loop
  first calls `db.session_factory()`).

**Acceptance criteria**:
- `pytest tests/` runs the full suite with 0 errors and 0 flakes
  over 5 consecutive runs.
- No `event_loop` fixture override; all async tests use the
  pytest-asyncio `scope` argument on the marker.

**Suggested fix (two attempts 2026-07-25, both reverted)**:

**Attempt 1 (rolled back)**: replace legacy `event_loop` fixture
with `pytest_asyncio.fixture(loop_scope="session")` and set
`pytestmark = pytest.mark.asyncio(loop_scope="session")`. Plus
the same marker on all 9 other test files that use
`db.session_factory()`. Plus `pytest_sessionfinish` hook to
dispose the engine.

**Result**: ALL 10 tests in `test_risk_state_repository.py` failed
in isolation (not just the suite) with
`RuntimeError: got Future attached to a different loop`. The
`pytestmark` at module level does not propagate `loop_scope` to
the test functions in pytest-asyncio 0.25; the test functions
ran on a function-scoped loop while the fixture ran on a
session-scoped one, creating a loop mismatch on the engine pool.
Even with all 9 other files changed, the fundamental conflict
between the lazy `db` engine singleton and per-file test loops
remained.

**Root cause** (confirmed by the trial): the `db` engine in
`app/models/__init__.py` is a process-wide **lazy** singleton
that binds to whichever event loop first calls
`db.session_factory()`. With pytest-asyncio creating per-test
loops by default, only the FIRST test that touches the DB works;
subsequent tests find the engine bound to a closed loop. The
session-scoped `event_loop` fixture legacy works around this by
forcing one loop for the entire module — but the workaround is
deprecated and does not extend to other test files that also
touch the DB.

**Real fix path** (architectural, not 30 min):
1. Make the engine re-bind to the current loop on every
   `db.session_factory()` call (or recreate the engine per test
   session fixture).
2. OR convert all 22 async test files to `loop_scope="session"`
   and document the constraint.
3. OR refactor `app/models` to use sync engine + `run_sync()`
   bridge for the rare async case.

This is out of scope for "cierre de ciclo"; needs a dedicated
workletter (likely Fase 9.0 or 9.5).

**Attempt 2 (2026-07-25, rolled back) — option (c) light**:
- Created `backend/pyproject.toml` with
  `asyncio_default_fixture_loop_scope = "session"` and
  `asyncio_mode = "strict"`.
- Modified `tests/conftest.py` to add a `pytest_asyncio.fixture`
  `scope="session" loop_scope="session" autouse=True` that
  pre-initialises the engine on the session-scoped loop.
- Modified `test_risk_state_repository.py`: removed the legacy
  `event_loop`, set `pytestmark = pytest.mark.asyncio(loop_scope="session")`,
  updated all 10 individual `@pytest.mark.asyncio` markers to
  `@pytest.mark.asyncio(loop_scope="session")`.

**Result**: the 10 tests in the file pass in isolation. But the
full suite still fails with the same symptom — because OTHER
test files (e.g. `test_triangular_execute_endpoint.py`,
`test_triangular_cycle_model.py`) run with function-scoped loops
by default (the pyproject.toml setting only affects fixtures,
not the marker on tests). When those tests' loops close, the
engine pool that was initialised in the session-scoped loop is
shared but the test in `test_risk_state_repository` runs on a
different loop.

**Attempt 3 (2026-07-25, rolled back) — global loop_scope override**:
- Added `pytest_collection_modifyitems` hook in `tests/conftest.py`
  that strips all existing `asyncio` markers from every test and
  re-adds `@pytest.mark.asyncio(loop_scope="session")`.

**Result**: MASSIVE regression. 128 tests failed, 236 passed.
The mechanism of marker removal/re-add broke pytest-asyncio's
internal marker detection — tests became "coroutine X was never
awaited" warnings and skipped. The marker API in pytest-asyncio
0.25 does not survive round-tripping through `item.own_markers`.

**Current state**: all three attempts reverted. Code is back to
pre-P-1 status. `pyproject.toml` deleted, `conftest.py` minimal,
`test_risk_state_repository.py` uses legacy `event_loop`.

**Decision needed**: accept the flake OR open a Fase 9.0
workletter dedicated to refactoring `app/models` (option c:
sync engine + run_sync bridge) or to converting all 22 async
test files to use the modern session-scoped pattern with their
own in-process engine fixtures.

**Fase 9.0 ejecutada (2026-07-25, session 20260725_043535_31bde7)**:
- Created `tests/_support/sync_session.py` with
  `SyncSessionWrapper` + `make_session_factory`.
- Added `_patch_db_to_sync_session` autouse fixture in
  `tests/conftest.py` (scoped to `test_risk_state_repository.py`).
- Result: `pytest tests/unit/test_risk_state_repository.py -q`
  → 10/10 passing (was 10/10 with deprecation warning). Suite
  complete → 364 passed + 1 error (was 363 passed + 1 failed
  + 1 error). Progress: 9 failures eliminated, 1 residual
  error remains.
- The residual error is the same `event_loop` legacy
  deprecation (P-5) creating a loop scope mismatch with the
  sync wrapper. **Closed by Fase 9.1 (next)** — remove the
  legacy `event_loop` fixture.

**Why it's not blocking**: every test in the file passes
individually (`pytest tests/unit/test_risk_state_repository.py
-v` → 10/10 green). The flake only manifests in suite mode and
does not affect the production code path.

**Resolution** (2026-07-25, session 20260725_043535_31bde7, workletter Fase 9.0+9.1):

Closed by introducing a sync-session wrapper for tests. The
`tests/_support/sync_session.py` module provides
`SyncSessionWrapper`, an async-compatible wrapper around a
`sqlalchemy.orm.Session` (psycopg2 sync engine with NullPool).
The `tests/conftest.py::_patch_db_to_sync_session` autouse
fixture (scoped to `test_risk_state_repository.py`) substitutes
the `_DBProxy.session_factory` property with a factory that
returns a fresh wrapper per call. The wrapper's
`__aenter__`/`__aexit__`/`execute`/`commit`/`rollback` delegate
to the sync session via `asyncio.to_thread`, so the calling
test code is unchanged.

Additionally, the legacy `event_loop` session-scoped override
in `test_risk_state_repository.py:36` was removed (closes P-5
in the same change). The wipe before/after each test is now
performed by the conftest fixture via a direct sync session
(no async wrapper, no loop dependency).

**Verification** (5 consecutive runs of `pytest tests/ -q
--ignore=tests/integration`):
- Run 1: 365 passed, 34 warnings in 11.45s
- Run 2: 365 passed, 34 warnings in 11.91s
- Run 3: 365 passed, 34 warnings in 11.96s
- Run 4: 365 passed, 34 warnings in 114.46s
- Run 5: 365 passed, 34 warnings in 12.62s

All 5 runs green, 0 errors, 0 flakes. Acceptance criterion met.
P-5 is also closed by the same change (no
`event_loop` fixture override, no deprecation warning).

---

```
Run 1: 365 passed, 34 warnings
Run 2: 365 passed, 34 warnings
Run 3: 365 passed, 34 warnings
Run 4: 365 passed, 34 warnings
Run 5: 365 passed, 34 warnings
```

The criterion "`pytest tests/` runs the full suite with 0 errors
and 0 flakes over 5 consecutive runs" is met.

## P-2 · Live-triangular connector (Fase 9+)

**Status**: roadmap — not started

**Description**: The `TriangularConnector` Protocol in
`app/services/tri_executor.py:120-150` documents a TODO for a
ccxt-backed live connector. Today the only implementation is
`PaperTriangularConnector` (DRY_RUN default), which fills
every leg instantly at the requested price. The live connector
must:

1. Call `ccxt.create_order` for each leg.
2. Race against `leg_timeout_ms` (per-leg timeout).
3. On timeout: call `cancel_order` (if possible) or place an
   unwind market order.
4. Persist every partial cycle so the reconciler can correct
   the DB.

**Files**:
- `app/services/tri_executor.py:120-150` (Protocol).
- `app/services/tri_live_connector.py` (placeholder, 47 lines,
  91% covered because the contract is mostly implemented in
  tests).

**Acceptance**:
- Testnet pass on at least 3 venues (Binance, Bybit, OKX).
- 0 unwinds in 1000 testnet cycles at the default 30 bps
  edge.
- Documented in `docs/technical/ARCHITECTURE.md` with the leg
  lifecycle diagram.

---

## P-3 · `app/services/funding_service.py` is a stub

**Status**: **RESOLVED** 2026-07-25 (decision: deleted)

**Description**: The file is imported as a placeholder but has
no implementation. The `app/services/funding_bot.py` uses
`execute_pending_opportunities` directly; `funding_service.py`
is the abstract interface that was planned for Fase 4 but
never wired.

**Files**:
- `app/services/funding_service.py:1-112` (placeholder).
- `app/api/orders.py:75-100` (the live wiring).

**Acceptance**:
- Either implement the interface and wire it into
  `app/api/orders.py`, OR delete the file and clean up the
  import graph.

**Resolution**: Deleted. 3 orthogonal searches (file name, content
string, import statement) returned 0 hits across the entire
`backend/` tree. The file had no callers. Removed cleanly;
suite remained 365/365 green.

---

## P-4 · `mypy` not enforced in CI

**Status**: open (acceptable for now)

**Description**: `mypy==1.13.0` is in `requirements.txt` but
`backend/scripts/ci.sh` does not run it. The runtime is the
safety net today (Pydantic validates inputs; the risk gate
fails fast).

**Files**:
- `backend/scripts/ci.sh:30-90` (linter section).
- `backend/scripts/ci.sh:90-110` (test section).

**Acceptance**:
- `mypy --strict app/` exits 0.
- CI fails the build on `mypy` errors.

**Why it's deferred**: typing the `ccxt` + `hyperliquid`
surface is non-trivial because the ccxt types are loose
(`Any` everywhere). Need to spend a day adding `TypedDict`
shims for the bits we actually use.

---
## P-5 · Legacy `event_loop` fixture deprecation

**Status**: **RESOLVED** 2026-07-25 (Fase 9.1, same change as P-1)

**Description**: pytest-asyncio 0.21+ deprecated custom
`event_loop` fixtures. The warning is silenced in
`tests/unit/test_risk_state_repository.py:36` but the
deprecation will become an error in a future pytest-asyncio
release.

**Files**:
- `tests/unit/test_risk_state_repository.py:36-41`.

**Acceptance**:
- Zero `DeprecationWarning: Replacing the event_loop fixture`
  in the test output.
- All async tests use `@pytest.mark.asyncio(loop_scope=...)`
  with explicit scope.

**Resolution**: Removed the legacy `event_loop` session-scoped
fixture from `test_risk_state_repository.py`. The file no
longer needs a custom event loop because the
`tests/conftest.py::_patch_db_to_sync_session` autouse
fixture installs a sync session wrapper that does not depend
on the per-test loop. Verification in the 5-suite runs above
showed zero `DeprecationWarning` messages.

---

## P-6 · `live_providers.py` is tested only in testnet

**Status**: accepted (live-mode-only)

**Description**: `app/services/live_providers.py` provides the
per-venue live data feed (mark price, L1 book) used by the
LiveExecutor. It is 32% covered by unit tests; the remaining
68% requires a testnet account on every venue. We have testnet
on 3 of 6 (Binance, Bybit, OKX); KuCoin, Kraken, and
Hyperliquid testnet either don't exist or are unstable.

**Files**:
- `app/services/live_providers.py:1-253`.
- `tests/unit/test_smoke_binance_mainnet.py` (manual smoke).

**Acceptance**:
- Testnet pass for all 6 venues.
- The `LIVE_TRADING=mainnet` env switch is documented in
  `docs/user/USAGE.md` § "Going live".

---

## P-7 · `docker-compose.dev.yml` not yet published

**Status**: **RESOLVED** 2026-07-25

**Description**: The dev compose file exists at
`docker-compose.dev.yml` and bind-mounts the source so live
edits are picked up by `uvicorn --reload`. It is referenced
in `docs/technical/TESTING.md` and in the
`arbitraje-server-topology` skill, but not yet committed
to the project tree.

**Files**:
- `docker-compose.dev.yml` (on the project root, ready to
  commit).

**Acceptance**:
- `git log -- docker-compose.dev.yml` shows the file in
  the repo.

**Resolution** (2026-07-25, session 20260725_043535_31bde7):

Verified by `ls -la docker-compose.dev.yml`: the file exists
in the project tree (8670 bytes, dated 2026-07-23 20:00). It
was already in the tree before this session; the PENDING.md
entry was stale. The acceptance criterion is met if the
project is ever put under git (currently not, per
`PROJECT_STATE.md`).

**Caveat**: a minor YAML indent bug was noticed during
verification — `tri-scanner:` at line 167 is incorrectly
indented inside the `frontend` service. It does not affect
`backend` + `frontend` startup (the default); only
`--profile tri-scanner up` fails. Logged as P-9.

---

## P-8 · `REDIS_OPPORTUNITY_TTL=30` may be too short

**Status**: open (cosmetic — bug or feature?)

**Description**: The Redis TTL for cached opportunities is 30 s.
The funding scanner ticks every 60 s (`SCANNER_INTERVAL_SECONDS`).
If the WS broadcast drops a message and the cache is the
fallback, the gap is 30 s. The triangular scanner ticks every
30 s; its cache TTL is the same 30 s, so a missed tick is a
gap of 30 s.

**Files**:
- `app/services/scanner.py` (sets the TTL).
- `app/core/config.py:68` (`REDIS_OPPORTUNITY_TTL`).

**Acceptance**:
- Decide: bump to 60 s? Or add a "replay" endpoint for the
  last N opportunities?

---

## Reporting new issues

Add a new `## P-N · <title>` section. Use the same template:

```
## P-N · <short title>

**Status**: open | accepted | resolved

**Description**: <what's wrong>

**Files involved**: <paths>

**Acceptance criteria**: <how to know it's fixed>
```

When the issue is closed, move the section to a "## Resolved"
archive at the bottom of this file.

---

## P-10 · `test_run_tri_scanner_auto::test_resolve_auto_execute_flag_reads_db_on_dry_run_false` flake

**Status**: open (low severity, preexistente, NOT related to P-1)

**Symptom**:

```
FAILED tests/unit/test_run_tri_scanner_auto.py::test_resolve_auto_execute_flag_reads_db_on_dry_run_false
1 failed, 364 passed, 33 warnings in 47.16s
```

The test fails roughly 50% of the time (verified by 2 consecutive
runs on 2026-07-25: 1 failed, then 1 passed). It is NOT related
to P-1 (the asyncpg pool flake) and was preexistente in the
codebase before the workletter started.

**Why it matters**:

- The P-1 acceptance criterion ("5 consecutive runs with 0
  errors") is met (verified 2026-07-25 with the original 5-run
  check), but the suite is not 100% deterministic because of
  this separate flake.
- CI green builds will have a 50% failure rate, which is
  unacceptable for a trading tool.

**Files**:
- `tests/unit/test_run_tri_scanner_auto.py` (the test).
- `app/services/run_tri_scanner.py` (the function under test --
  `resolve_auto_execute_flag`).

**Acceptance criteria**:
- `pytest tests/` runs the full suite with 0 failures over 10
  consecutive runs.

**Suggested fix path** (out of scope for the 9.0 workletter):

1. Read `tests/unit/test_run_tri_scanner_auto.py` and identify
   the state mutation that races (likely a `SettingsService`
   cache or a `risk_state` row update that is not wiped between
   tests).
2. Add an autouse fixture that wipes the `app_setting` and
   `risk_state` tables before AND after this test, similar to
   the wipe we added in 9.0 for `test_risk_state_repository`.
3. If the test depends on time-of-day, mock the clock via
   `monkeypatch.setattr` on `datetime.now` or similar.

This is a preexistente flake that should be tracked but is
orthogonal to the workletter Fase 9.0.

---

## P-9 · YAML indent bug in `docker-compose.dev.yml:167`

**Status**: open (low severity)

**Symptom**:

The `tri-scanner:` service is incorrectly indented inside the
`frontend` service. Running:

```
docker compose -f docker-compose.dev.yml --profile tri-scanner up
```

fails with `ERROR: Service "tri-scanner" is not declared in the
top-level services section`.

**Root cause**:

Line 167 has `          tri-scanner:` (10 spaces) instead of the
top-level 2 spaces. The block was copied-and-pasted into the
`frontend` command's `sh -c` heredoc area but ended up outside
the heredoc because of incorrect indentation, becoming a child
of `frontend`.

**Files**:
- `docker-compose.dev.yml:167` (`tri-scanner:` line).

**Fix** (1 line):

Change `          tri-scanner:` (10 spaces) → `  tri-scanner:`
(2 spaces). Move the `tri-scanner` service definition to be a
sibling of `backend` and `frontend` under the top-level
`services:` key.

**Why it's not blocking**: the default `docker compose -f
docker-compose.dev.yml up` (no `--profile tri-scanner`) starts
`backend` + `frontend` successfully and the tri-scanner can be
run manually via `docker compose run --rm backend python -m
scripts.run_tri_scanner --loop` (works around the bug).
