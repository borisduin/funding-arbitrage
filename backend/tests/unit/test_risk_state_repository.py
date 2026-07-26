"""Tests for the persistent RiskManager state (Fase 8.6.C).

The RiskManager singleton holds mutable counters (EquityState,
DailyRiskState) that survive restarts. This module persists them to a
single-row Postgres table (``risk_state``) so the daemon picks up where
it left off after a reboot.

The repository is a thin async wrapper over the ORM row. It enforces:

    - One row only (id=1). create() is a no-op if the row exists.
    - update() bumps the ``version`` column for optimistic locking.
    - reset_daily() is idempotent: only mutates when the calendar date
      rolls over (UTC).
    - record_trade_close() converts the realised PnL into a percentage
      of equity and updates consecutive-loss counters atomically.

Since Fase 9.0 (2026-07-25), the ``_patch_db_to_sync_session``
autouse fixture in ``tests/conftest.py`` substitutes the global
``_DBProxy.session_factory`` property with a sync wrapper backed by
a psycopg2 engine with NullPool. The same fixture also wipes the
``risk_state`` table before and after every test via a direct sync
session, so no async ``event_loop`` fixture is needed here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio

from app.services.risk_state_repository import RiskState, RiskStateRepository


# Every test in this module is async. No session-scoped event_loop
# is needed; the sync wrapper handles all DB access without binding
# to a per-test loop.
pytestmark = pytest.mark.asyncio


@pytest.mark.asyncio
async def test_create_persists_initial_state_when_row_absent() -> None:
    """create() inserts a row with the provided initial state."""
    repo = RiskStateRepository()
    state = RiskState(
        current_equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("0"),
        trades_today=0,
        entries_this_funding_interval=0,
        consecutive_losses=0,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    )
    await repo.create(state)
    loaded = await repo.load()
    assert loaded is not None
    assert loaded.current_equity == Decimal("10000")
    assert loaded.peak_equity == Decimal("10000")


@pytest.mark.asyncio
async def test_load_returns_none_when_no_row() -> None:
    """load() returns None if the bootstrap row has not been created."""
    repo = RiskStateRepository()
    loaded = await repo.load()
    assert loaded is None


@pytest.mark.asyncio
async def test_update_bumps_version_and_persists_new_state() -> None:
    """update() writes the supplied state and bumps version monotonically.

    The repository uses last-write-wins with monotonic version: any
    write increments version beyond the previous max. We check the
    persisted fields (equity, trades_today) and that version strictly
    increased.
    """
    repo = RiskStateRepository()
    state = RiskState(
        current_equity=Decimal("5000"),
        peak_equity=Decimal("5000"),
        pnl_pct_today=Decimal("0"),
        trades_today=0,
        entries_this_funding_interval=0,
        consecutive_losses=0,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    )
    await repo.create(state)
    new_state = RiskState(
        current_equity=Decimal("5500"),
        peak_equity=Decimal("5500"),
        pnl_pct_today=Decimal("10"),
        trades_today=1,
        entries_this_funding_interval=1,
        consecutive_losses=0,
        last_funding_interval_at=datetime.now(UTC),
        today=datetime.now(UTC).date(),
        version=state.version + 1,
    )
    await repo.update(new_state)
    loaded = await repo.load()
    assert loaded is not None
    assert loaded.current_equity == Decimal("5500")
    assert loaded.trades_today == 1
    assert loaded.version > state.version  # monotonically increasing


@pytest.mark.asyncio
async def test_record_trade_close_updates_equity_and_consec_losses() -> None:
    """record_trade_close() applies pnl to equity and updates consecutive_losses."""
    repo = RiskStateRepository()
    await repo.create(RiskState(
        current_equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("0"),
        trades_today=0,
        entries_this_funding_interval=0,
        consecutive_losses=0,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    ))
    new_equity, new_pnl_pct, new_consec = await repo.record_trade_close(
        realized_pnl_usd=Decimal("-100"),
        is_loss=True,
    )
    assert new_equity == Decimal("9900")
    assert new_pnl_pct == Decimal("-1")  # -100/10000 * 100
    assert new_consec == 1


@pytest.mark.asyncio
async def test_record_trade_close_resets_consec_on_win() -> None:
    """A winning trade zeroes consecutive_losses."""
    repo = RiskStateRepository()
    await repo.create(RiskState(
        current_equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("-2"),
        trades_today=2,
        entries_this_funding_interval=0,
        consecutive_losses=2,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    ))
    _, _, new_consec = await repo.record_trade_close(
        realized_pnl_usd=Decimal("50"),
        is_loss=False,
    )
    assert new_consec == 0


@pytest.mark.asyncio
async def test_record_trade_close_increments_consec_on_consecutive_loss() -> None:
    repo = RiskStateRepository()
    await repo.create(RiskState(
        current_equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("0"),
        trades_today=0,
        entries_this_funding_interval=0,
        consecutive_losses=1,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    ))
    _, _, new_consec = await repo.record_trade_close(
        realized_pnl_usd=Decimal("-50"),
        is_loss=True,
    )
    assert new_consec == 2


@pytest.mark.asyncio
async def test_record_trade_close_updates_peak_equity_on_new_high() -> None:
    repo = RiskStateRepository()
    await repo.create(RiskState(
        current_equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("0"),
        trades_today=0,
        entries_this_funding_interval=0,
        consecutive_losses=0,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    ))
    new_equity, _, _ = await repo.record_trade_close(
        realized_pnl_usd=Decimal("500"),  # +5%
        is_loss=False,
    )
    assert new_equity == Decimal("10500")
    loaded = await repo.load()
    assert loaded is not None
    assert loaded.peak_equity == Decimal("10500")


@pytest.mark.asyncio
async def test_reset_daily_when_date_changed() -> None:
    """reset_daily() zeroes per-day counters if the calendar date has rolled over."""
    repo = RiskStateRepository()
    yesterday = (datetime.now(UTC) - timedelta(days=1)).date()
    await repo.create(RiskState(
        current_equity=Decimal("9500"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("-5"),
        trades_today=4,
        entries_this_funding_interval=2,
        consecutive_losses=1,
        last_funding_interval_at=datetime.now(UTC) - timedelta(days=1),
        today=yesterday,
    ))
    await repo.reset_daily_if_new_day()
    loaded = await repo.load()
    assert loaded is not None
    assert loaded.trades_today == 0
    assert loaded.entries_this_funding_interval == 0
    assert loaded.pnl_pct_today == Decimal("0")
    assert loaded.today == datetime.now(UTC).date()


@pytest.mark.asyncio
async def test_reset_daily_no_op_when_same_day() -> None:
    """reset_daily_if_new_day() is a no-op if we are still on the same date."""
    repo = RiskStateRepository()
    today = datetime.now(UTC).date()
    await repo.create(RiskState(
        current_equity=Decimal("9500"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("-5"),
        trades_today=4,
        entries_this_funding_interval=2,
        consecutive_losses=1,
        last_funding_interval_at=datetime.now(UTC),
        today=today,
    ))
    await repo.reset_daily_if_new_day()
    loaded = await repo.load()
    assert loaded is not None
    assert loaded.trades_today == 4  # unchanged
    assert loaded.pnl_pct_today == Decimal("-5")


@pytest.mark.asyncio
async def test_record_funding_interval_entry_increments_counter() -> None:
    """When a new entry is recorded for the current funding interval, counter++."""
    repo = RiskStateRepository()
    await repo.create(RiskState(
        current_equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        pnl_pct_today=Decimal("0"),
        trades_today=0,
        entries_this_funding_interval=0,
        consecutive_losses=0,
        last_funding_interval_at=None,
        today=datetime.now(UTC).date(),
    ))
    new_count = await repo.record_funding_interval_entry()
    assert new_count == 1
    new_count = await repo.record_funding_interval_entry()
    assert new_count == 2
