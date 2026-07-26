"""Tests for the ExecutionService (delta-neutral paper trade builder)."""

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
    Order,
    OrderSide,
    OrderStatus,
    Position,
    PositionStatus,
)
from app.services.execution import ExecutionService


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch: pytest.MonkeyPatch):
    """Swap db.session_factory for an in-memory SQLite engine, isolated per test."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    # Monkeypatch the module-level db proxy used by ExecutionService.
    class _Stub:
        def __init__(self, f):
            self._f = f
        @property
        def session_factory(self):
            return self._f
    import app.services.execution as ex_mod
    monkeypatch.setattr(ex_mod, "db", _Stub(factory))

    yield factory
    await engine.dispose()


def _opportunity() -> Opportunity:
    return Opportunity(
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


@pytest.mark.asyncio
async def test_execution_creates_position_with_two_paper_orders(in_memory_db) -> None:
    async with in_memory_db() as session:
        session.add(_opportunity())
        await session.commit()
        opp_id = (await session.execute(
            select(Opportunity.id)
        )).scalar_one()

    svc = ExecutionService()
    result = await svc.place_delta_neutral(
        opportunity_id=opp_id,
        quantity=Decimal("0.01"),
        entry_price_long=Decimal("60000"),
        entry_price_short=Decimal("60010"),
    )

    assert result.success is True
    assert result.position_id is not None
    assert result.long_order_id is not None
    assert result.short_order_id is not None

    async with in_memory_db() as session:
        pos = (await session.execute(
            select(Position).where(Position.id == result.position_id)
        )).scalar_one()
        orders = (await session.execute(
            select(Order).where(Order.id.in_([result.long_order_id, result.short_order_id]))
        )).scalars().all()

    assert pos.status == PositionStatus.OPEN
    assert pos.asset == "BTC"
    assert pos.quantity == Decimal("0.01")
    assert pos.entry_price_long == Decimal("60000")
    assert pos.entry_price_short == Decimal("60010")
    assert pos.opportunity_id == opp_id
    assert pos.long_order_id == result.long_order_id
    assert pos.short_order_id == result.short_order_id

    # Long leg is a BUY on long_venue; short leg is a SELL on short_venue.
    long_order = next(o for o in orders if o.id == result.long_order_id)
    short_order = next(o for o in orders if o.id == result.short_order_id)
    assert long_order.side == OrderSide.BUY
    assert short_order.side == OrderSide.SELL
    assert long_order.is_paper is True
    assert short_order.is_paper is True
    assert long_order.status == OrderStatus.FILLED  # paper = instantly filled
    assert short_order.status == OrderStatus.FILLED
    assert long_order.avg_fill_price == Decimal("60000")
    assert short_order.avg_fill_price == Decimal("60010")


@pytest.mark.asyncio
async def test_execution_marks_opportunity_as_executed(in_memory_db) -> None:
    async with in_memory_db() as session:
        session.add(_opportunity())
        await session.commit()
        opp_id = (await session.execute(
            select(Opportunity.id)
        )).scalar_one()

    await ExecutionService().place_delta_neutral(
        opportunity_id=opp_id,
        quantity=Decimal("0.01"),
        entry_price_long=Decimal("60000"),
        entry_price_short=Decimal("60010"),
    )

    async with in_memory_db() as session:
        opp = (await session.execute(
            select(Opportunity).where(Opportunity.id == opp_id)
        )).scalar_one()
    assert opp.status == OpportunityStatus.EXECUTED


@pytest.mark.asyncio
async def test_execution_unknown_opportunity_returns_failure(in_memory_db) -> None:
    result = await ExecutionService().place_delta_neutral(
        opportunity_id="nonexistent",
        quantity=Decimal("0.01"),
        entry_price_long=Decimal("60000"),
        entry_price_short=Decimal("60010"),
    )
    assert result.success is False
    assert "not found" in (result.error or "").lower()
