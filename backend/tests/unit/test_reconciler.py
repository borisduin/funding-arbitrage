"""Tests for the Reconciler (close a position, materialize a Trade, update risk)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Base,
    Opportunity,
    OpportunityStatus,
    Position,
    PositionStatus,
    Trade,
)
from app.risk.risk_manager import EquityState, RiskManager
from app.services.execution import ExecutionService
from app.services.reconciler import CloseResult, Reconciler


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch: pytest.MonkeyPatch):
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

    import app.services.execution as ex_mod
    import app.services.reconciler as re_mod
    import app.services.risk_state_repository as rsr_mod

    monkeypatch.setattr(ex_mod, "db", _Stub(factory))
    monkeypatch.setattr(re_mod, "db", _Stub(factory))
    monkeypatch.setattr(rsr_mod, "db", _Stub(factory))

    yield factory
    await engine.dispose()


async def _seed_position(factory) -> tuple[str, Decimal]:
    """Seed an opportunity, execute it, return (position_id, entry_spread)."""
    async with factory() as session:
        opp = Opportunity(
            asset="BTC",
            long_venue="binanceusdm",
            short_venue="bybit",
            long_symbol="BTC/USDT:USDT",
            short_symbol="BTC/USDT:USDT",
            long_funding_rate=Decimal("0.0001"),
            short_funding_rate=Decimal("0.0009"),
            spread_pct=Decimal("20"),
            net_apr_pct=Decimal("15"),
            min_volume_usd=Decimal("1000000"),
            status=OpportunityStatus.NEW,
            expires_at=datetime.now(timezone.utc),
        )
        session.add(opp)
        await session.commit()
        opp_id = opp.id

    result = await ExecutionService().place_delta_neutral(
        opportunity_id=opp_id,
        quantity=Decimal("0.01"),
        entry_price_long=Decimal("60000"),
        entry_price_short=Decimal("60010"),
    )
    assert result.success
    return result.position_id, Decimal("0.0167")  # (60010-60000)/60000 = 0.000166 → 0.0167%


@pytest.mark.asyncio
async def test_reconciler_closes_position_and_materializes_trade(in_memory_db) -> None:
    position_id, _ = await _seed_position(in_memory_db)
    risk = RiskManager(equity=EquityState(current_equity=Decimal("10000"), peak_equity=Decimal("10000")))

    result = await Reconciler(risk).close_position(
        position_id=position_id,
        funding_collected=Decimal("12.5"),
        realized_pnl=Decimal("8.4"),
        fees_paid=Decimal("0.1"),
        hold_duration_hours=Decimal("6.5"),
        close_reason="manual",
    )
    assert isinstance(result, CloseResult)
    assert result.success is True
    assert result.trade_id is not None

    async with in_memory_db() as session:
        pos = (await session.execute(
            select(Position).where(Position.id == position_id)
        )).scalar_one()
        trades = (await session.execute(
            select(Trade).where(Trade.position_id == position_id)
        )).scalars().all()

    assert pos.status == PositionStatus.CLOSED
    assert pos.closed_at is not None
    # Tolerant of SQLite's NUMERIC(38,18) roundtrip drift (8.4 reads back as
    # 8.400000000000000355). The reconciler quantizes the input; the test only
    # requires that the value be within NUMERIC(38,18) precision of the input.
    assert abs(pos.funding_collected - Decimal("12.5")) < Decimal("0.000001")
    assert abs(pos.realized_pnl - Decimal("8.4")) < Decimal("0.000001")
    assert len(trades) == 1
    t = trades[0]
    assert t.asset == "BTC"
    assert abs(t.funding_collected - Decimal("12.5")) < Decimal("0.000001")
    assert abs(t.realized_pnl - Decimal("8.4")) < Decimal("0.000001")
    assert abs(t.fees_paid - Decimal("0.1")) < Decimal("0.000001")
    assert t.hold_duration_hours == Decimal("6.5")
    assert t.is_paper is True
    assert t.close_reason == "manual"

    # RiskManager must have been updated: positive PnL → consecutive_losses = 0,
    # pnl_pct_today = realized / equity = 0.084%.
    assert risk.daily.consecutive_losses == 0
    assert risk.daily.pnl_pct_today == pytest.approx(Decimal("0.084"))


@pytest.mark.asyncio
async def test_reconciler_persists_risk_state_after_close(in_memory_db) -> None:
    """Bug fix: close_position persists the updated RiskManager to the DB.

    Previously the Reconciler mutated the in-memory ``RiskManager`` but
    never wrote the new counters back to the ``risk_state`` row. After
    a restart the daily PnL / consecutive-losses would reset to zero and
    the bot could re-fire MAX_TRADES_PER_DAY * N more times.

    The Reconciler must accept a ``state_repo`` and call ``update`` after
    the close commits so the row reflects the new equity, pnl_pct_today,
    consecutive_losses, and trades_today.
    """
    from datetime import UTC as _UTC
    from datetime import date as _date
    from datetime import datetime as _dt

    from app.models import RiskStateRow
    from app.services.risk_state_repository import RiskStateRepository

    position_id, _ = await _seed_position(in_memory_db)
    risk = RiskManager(equity=EquityState(current_equity=Decimal("10000"), peak_equity=Decimal("10000")))

    # Seed the singleton risk_state row.
    async with in_memory_db() as session:
        session.add(RiskStateRow(
            id=1,
            current_equity=Decimal("10000"),
            peak_equity=Decimal("10000"),
            pnl_pct_today=Decimal("0"),
            trades_today=1,
            entries_this_funding_interval=1,
            consecutive_losses=0,
            last_funding_interval_at=None,
            today=_dt.combine(_date.today(), _dt.min.time(), tzinfo=_UTC),
            version=0,
        ))
        await session.commit()

    repo = RiskStateRepository()
    state_before = await repo.load()
    assert state_before is not None
    assert state_before.pnl_pct_today == Decimal("0")

    result = await Reconciler(risk, state_repo=repo).close_position(
        position_id=position_id,
        funding_collected=Decimal("12.5"),
        realized_pnl=Decimal("-50.0"),  # loss
        fees_paid=Decimal("0.1"),
        hold_duration_hours=Decimal("6.5"),
        close_reason="stop_loss",
    )
    assert result.success

    state_after = await repo.load()
    assert state_after is not None
    # Loss: consecutive_losses went 0 -> 1, pnl_pct_today went to -50/10000*100 = -0.5
    assert state_after.consecutive_losses == 1
    assert abs(state_after.pnl_pct_today - Decimal("-0.5")) < Decimal("0.001")
    # trades_today is unchanged on close (it's incremented on open)
    assert state_after.trades_today == 1


@pytest.mark.asyncio
async def test_reconciler_marks_loss_increments_consecutive_losses(in_memory_db) -> None:
    position_id, _ = await _seed_position(in_memory_db)
    risk = RiskManager(equity=EquityState(current_equity=Decimal("10000"), peak_equity=Decimal("10000")))

    result = await Reconciler(risk).close_position(
        position_id=position_id,
        funding_collected=Decimal("1.0"),
        realized_pnl=Decimal("-3.0"),
        fees_paid=Decimal("0.1"),
        hold_duration_hours=Decimal("2"),
        close_reason="stop_loss",
    )
    assert result.success is True
    assert risk.daily.consecutive_losses == 1
    assert risk.daily.pnl_pct_today == pytest.approx(Decimal("-0.03"))


@pytest.mark.asyncio
async def test_reconciler_is_idempotent_on_already_closed_position(in_memory_db) -> None:
    position_id, _ = await _seed_position(in_memory_db)
    risk = RiskManager(equity=EquityState(current_equity=Decimal("10000"), peak_equity=Decimal("10000")))

    first = await Reconciler(risk).close_position(
        position_id=position_id,
        funding_collected=Decimal("1"),
        realized_pnl=Decimal("0"),
        fees_paid=Decimal("0"),
        hold_duration_hours=Decimal("1"),
        close_reason="first",
    )
    assert first.success is True
    second = await Reconciler(risk).close_position(
        position_id=position_id,
        funding_collected=Decimal("999"),
        realized_pnl=Decimal("0"),
        fees_paid=Decimal("0"),
        hold_duration_hours=Decimal("1"),
        close_reason="double",
    )
    assert second.success is False
    assert "already closed" in (second.error or "").lower()

    # Only one Trade materialized.
    async with in_memory_db() as session:
        trades = (await session.execute(
            select(Trade).where(Trade.position_id == position_id)
        )).scalars().all()
    assert len(trades) == 1
