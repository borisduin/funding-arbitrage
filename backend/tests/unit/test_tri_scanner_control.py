"""Tests for the tri_scanner_control singleton service (Fase 8.7).

The service owns the row that lets the dashboard request manual
scanner iterations. We exercise:

    * ``bootstrap_default_control_row`` -- the row is created
      exactly once across repeated calls.
    * ``request_run_now`` + ``consume_run_now_if_pending`` -- the
      request timestamps the column; the consumer clears it and
      only triggers when a *fresh* timestamp arrives.
    * ``mark_iteration_done`` -- updates the row's iteration
      counters after each scan.
    * ``get_status`` -- returns a dict compatible with the wire
      shape consumed by the dashboard's TriangularScannerControl
      component.

All tests run in-memory sqlite via the same in_memory_db fixture
the SettingsService tests use.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Base,
    TriangularScannerControl,
)


@pytest_asyncio.fixture
async def control_factory(monkeypatch: pytest.MonkeyPatch):
    """Yield an in-memory DB factory with the controls table migrated.

    Note: ``TriangularScannerControl`` only gets registered with
    ``Base.metadata`` if the module under test imported it -- which
    the test ensures by importing ``app.models`` at the top of this
    file.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    class _Stub:
        def __init__(self, f):
            self._f = f

        @property
        def session_factory(self):
            return self._f

    import app.models as models_mod
    monkeypatch.setattr(models_mod, "_db", _Stub(factory))
    yield factory
    await engine.dispose()


# ---------------------------------------------------------------------------
# bootstrap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bootstrap_creates_the_singleton_row(control_factory) -> None:
    from app.services.tri_scanner_control import (
        bootstrap_default_control_row,
        get_status,
    )

    await bootstrap_default_control_row()

    async with control_factory() as session:
        rows = (
            await session.execute(
                __import__("sqlalchemy").select(TriangularScannerControl)
            )
        ).scalars().all()
    assert len(rows) == 1
    assert rows[0].id == 1
    assert rows[0].last_iteration_status == "never"
    assert rows[0].iteration_count == 0

    # get_status reflects the freshly bootstrapped row.
    status = await get_status()
    assert status["iteration_count"] == 0
    assert status["last_iteration_status"] == "never"
    assert status["last_triangles_published"] == 0


@pytest.mark.asyncio
async def test_bootstrap_is_idempotent(control_factory) -> None:
    from app.services.tri_scanner_control import bootstrap_default_control_row

    await bootstrap_default_control_row()
    await bootstrap_default_control_row()
    await bootstrap_default_control_row()

    async with control_factory() as session:
        rows = (
            await session.execute(
                __import__("sqlalchemy").select(TriangularScannerControl)
            )
        ).scalars().all()
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# request_run_now + consume_run_now_if_pending
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_then_consume_fires(control_factory) -> None:
    from app.services.tri_scanner_control import (
        consume_run_now_if_pending,
        request_run_now,
    )
    await request_run_now()
    fired = await consume_run_now_if_pending(last_processed_at=None)
    assert fired is True


@pytest.mark.asyncio
async def test_consume_clears_the_flag(control_factory) -> None:
    from app.services.tri_scanner_control import (
        consume_run_now_if_pending,
        get_status,
        request_run_now,
    )

    await request_run_now()
    await consume_run_now_if_pending(last_processed_at=None)
    # Second consume: nothing pending.
    fired = await consume_run_now_if_pending(last_processed_at=datetime.now(UTC))
    assert fired is False
    status = await get_status()
    assert status["run_now_requested_at"] is None


@pytest.mark.asyncio
async def test_consume_skips_when_request_is_older_than_last_processed(
    control_factory,
) -> None:
    """If the manual-trigger timestamp is older than the daemon's
    last-processed mark, the consume is a no-op. This protects against
    serving a stale request after the daemon restarted.
    """
    from app.services.tri_scanner_control import (
        consume_run_now_if_pending,
        request_run_now,
    )

    await request_run_now()
    # Pretend the daemon has already processed a recent iteration.
    future = datetime.now(UTC) + timedelta(minutes=5)
    fired = await consume_run_now_if_pending(last_processed_at=future)
    assert fired is False


@pytest.mark.asyncio
async def test_request_then_request_second_time_only_latest_counts(
    control_factory,
) -> None:
    """Two rapid Run-Now clicks should only fire ONE extra iteration,
    not two. The consume pulls the (latest) timestamp and clears
    the column.
    """
    from app.services.tri_scanner_control import (
        consume_run_now_if_pending,
        request_run_now,
    )

    ts1 = await request_run_now()
    ts2 = await request_run_now()
    assert ts2 > ts1

    fired = await consume_run_now_if_pending(last_processed_at=ts1)
    assert fired is True
    # Second consume sees nothing -- the column was cleared.
    fired = await consume_run_now_if_pending(last_processed_at=ts2)
    assert fired is False


# ---------------------------------------------------------------------------
# mark_iteration_done + status round-trip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_iteration_done_increments_counters(control_factory) -> None:
    from app.services.tri_scanner_control import (
        bootstrap_default_control_row,
        get_status,
        mark_iteration_done,
    )

    await bootstrap_default_control_row()
    await mark_iteration_done(status="ok", triangles_published=3)
    await mark_iteration_done(status="empty", triangles_published=0)
    await mark_iteration_done(status="ok", triangles_published=2)

    status = await get_status()
    assert status["iteration_count"] == 3
    assert status["last_iteration_status"] == "ok"
    assert status["last_triangles_published"] == 2
    assert status["triangles_published_total"] == 5
    assert status["last_iteration_at"] is not None


@pytest.mark.asyncio
async def test_status_returns_iso_timestamps(control_factory) -> None:
    from app.services.tri_scanner_control import (
        bootstrap_default_control_row,
        get_status,
        mark_iteration_done,
    )

    await bootstrap_default_control_row()
    await mark_iteration_done(status="ok", triangles_published=0)
    status = await get_status()
    # last_iteration_at is a string, parseable by Date.parse on the
    # dashboard side. SQLite returns naive datetimes which the
    # service tags as UTC before serializing.
    assert isinstance(status["last_iteration_at"], str)
    parsed = datetime.fromisoformat(status["last_iteration_at"])
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    delta = abs((datetime.now(UTC) - parsed).total_seconds())
    assert delta < 60
