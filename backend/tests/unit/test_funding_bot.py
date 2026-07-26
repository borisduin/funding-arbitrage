"""Tests for the funding_bot orchestrator (Fase 8.8).

The orchestrator is the missing link between ``scanner.scan_once`` (detects
opportunities as ``status='new'``) and ``ExecutionService.place_delta_neutral``
(which creates the Position + 2 paper orders). It picks up NEW rows, runs them
through the RiskManager gate, and only delegates to execution on approve.

Pure orchestration test: in-memory SQLite, no live providers, RiskManager
injected. Loop tests are skipped -- they are covered by the lifespan smoke
test in scripts/.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Base,
    Opportunity,
    OpportunityStatus,
)
from app.risk.risk_manager import DailyRiskState, EquityState, RiskManager
from app.services.funding_bot import execute_pending_opportunities

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch: pytest.MonkeyPatch):
    """Swap funding_bot.db + execution.db for an in-memory SQLite engine."""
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
    import app.services.funding_bot as bot_mod
    import app.services.risk_state_repository as rsr_mod

    monkeypatch.setattr(bot_mod, "db", _Stub(factory))
    monkeypatch.setattr(ex_mod, "db", _Stub(factory))
    monkeypatch.setattr(rsr_mod, "db", _Stub(factory))

    yield factory
    await engine.dispose()


@pytest.fixture
def risk_manager() -> RiskManager:
    """Fresh RiskManager with defaults -- equity $10k, peak $10k, today=UTC."""
    return RiskManager(
        equity=EquityState(current_equity=Decimal("10000"), peak_equity=Decimal("10000")),
        daily=DailyRiskState(date=datetime.now(UTC).date()),
    )


def _new_opp(asset: str = "BTC", net_apr: Decimal = Decimal("25")) -> Opportunity:
    return Opportunity(
        asset=asset,
        long_venue="binanceusdm",
        short_venue="bybit",
        long_symbol="BTC/USDT:USDT",
        short_symbol="BTC/USDT:USDT",
        long_funding_rate=Decimal("0.0001"),
        short_funding_rate=Decimal("0.001"),
        spread_pct=Decimal("25"),
        net_apr_pct=net_apr,
        min_volume_usd=Decimal("1000000"),
        status=OpportunityStatus.NEW,
        expires_at=datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_executes_new_opportunities_only(
    in_memory_db, risk_manager, monkeypatch
):
    """Only NEW rows are picked up; executed/expired rows are skipped."""
    async with in_memory_db() as session:
        session.add(_new_opp(asset="BTC"))   # NEW
        session.add(_new_opp(asset="ETH"))   # NEW
        already = _new_opp(asset="SOL")
        already.status = OpportunityStatus.EXECUTED
        session.add(already)
        expired = _new_opp(asset="XRP")
        expired.status = OpportunityStatus.EXPIRED
        session.add(expired)
        await session.commit()

    result = await execute_pending_opportunities(risk_manager, max_new=10)
    assert result.executed == 2
    assert result.risk_rejected == 0
    assert result.skipped_max_new == 0


@pytest.mark.asyncio
async def test_risk_reject_leaves_opportunity_new(
    in_memory_db, monkeypatch
):
    """If RiskManager rejects, opportunity stays NEW and is not double-attempted."""
    # Equity at drawdown limit -- forces reject
    halted = RiskManager(
        equity=EquityState(
            current_equity=Decimal("8500"),  # -15% from peak 10000
            peak_equity=Decimal("10000"),
            drawdown_pct=Decimal("20"),  # > MAX_DRAWDOWN_PCT=15 -> reject
        ),
        daily=DailyRiskState(date=datetime.now(UTC).date()),
    )

    async with in_memory_db() as session:
        session.add(_new_opp(asset="BTC"))
        await session.commit()

    result = await execute_pending_opportunities(halted, max_new=10)
    assert result.executed == 0
    assert result.risk_rejected == 1

    async with in_memory_db() as session:
        rows = (await session.execute(
            __import__("sqlalchemy").select(Opportunity)
        )).scalars().all()
    assert rows[0].status == OpportunityStatus.NEW


@pytest.mark.asyncio
async def test_marks_executed_on_success(
    in_memory_db, risk_manager, monkeypatch
):
    """Successful execution flips NEW -> EXECUTED and creates a Position."""
    async with in_memory_db() as session:
        session.add(_new_opp(asset="BTC"))
        await session.commit()

    result = await execute_pending_opportunities(risk_manager, max_new=10)
    assert result.executed == 1

    async with in_memory_db() as session:
        opp = (await session.execute(
            __import__("sqlalchemy").select(Opportunity)
        )).scalar_one()
    assert opp.status == OpportunityStatus.EXECUTED


@pytest.mark.asyncio
async def test_respects_max_new_cap(in_memory_db, risk_manager):
    """max_new caps how many NEW opportunities are processed per call."""
    async with in_memory_db() as session:
        for i in range(5):
            session.add(_new_opp(asset=f"ASSET{i}"))
        await session.commit()

    result = await execute_pending_opportunities(risk_manager, max_new=2)
    assert result.executed == 2
    assert result.skipped_max_new == 3


@pytest.mark.asyncio
async def test_empty_db_returns_zero(in_memory_db, risk_manager):
    """No NEW opportunities -> zero counts across the board."""
    result = await execute_pending_opportunities(risk_manager, max_new=10)
    assert result.executed == 0
    assert result.risk_rejected == 0
    assert result.skipped_max_new == 0


@pytest.mark.asyncio
async def test_execute_pending_records_trade_open(
    in_memory_db, risk_manager, monkeypatch
):
    """Successful execution increments trades_today + entries_this_funding_interval.

    Bug fix: previously the orchestrator never called
    ``risk_manager.record_trade_open()``, so R8 (max 4 trades/day, max 2
    entries/funding interval) was effectively disabled. This test
    guards the wiring.
    """
    async with in_memory_db() as session:
        session.add(_new_opp(asset="BTC"))
        await session.commit()

    assert risk_manager.daily.trades_today == 0
    assert risk_manager.daily.entries_this_funding_interval == 0

    result = await execute_pending_opportunities(risk_manager, max_new=10)
    assert result.executed == 1

    # After a successful execution, the in-process risk manager must reflect
    # the open. R8 / R5 enforcement happens here on the next evaluate_entry().
    assert risk_manager.daily.trades_today == 1
    assert risk_manager.daily.entries_this_funding_interval == 1


@pytest.mark.asyncio
async def test_execute_pending_persists_risk_state(
    in_memory_db, risk_manager, monkeypatch
):
    """After execution, the risk_state row in the DB is updated.

    Bug fix: previously mutations were kept only in process memory. A
    backend restart would reset trades_today back to zero and re-arm
    R8, allowing the bot to fire MAX_TRADES_PER_DAY * 2 trades on day 1
    of every restart. Now the repo persists on every open.
    """
    from datetime import UTC as _UTC
    from datetime import date as _date

    from app.models import RiskStateRow
    from app.services.risk_state_repository import RiskStateRepository

    # Seed an initial risk_state row so the repo has something to update.
    async with in_memory_db() as session:
        session.add(RiskStateRow(
            id=1,
            current_equity=Decimal("10000"),
            peak_equity=Decimal("10000"),
            pnl_pct_today=Decimal("0"),
            trades_today=0,
            entries_this_funding_interval=0,
            consecutive_losses=0,
            last_funding_interval_at=None,
            today=datetime.combine(_date.today(), datetime.min.time(), tzinfo=_UTC),
            version=0,
        ))
        session.add(_new_opp(asset="BTC"))
        await session.commit()

    repo = RiskStateRepository()
    state_before = await repo.load()
    assert state_before is not None
    assert state_before.trades_today == 0

    result = await execute_pending_opportunities(risk_manager, max_new=10, state_repo=repo)
    assert result.executed == 1

    state_after = await repo.load()
    assert state_after is not None
    assert state_after.trades_today == 1
    assert state_after.entries_this_funding_interval == 1
