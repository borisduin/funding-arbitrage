"""Tests for triangular cycle-level tracking (Fase 9.3).

Right now the executor persists 3 Order rows per cycle and an entry in
the ``triangular_opportunities`` table, but there is no place that
records "this 3-leg cycle as a single unit: tag X, venue Y, status Z,
realized_pnl T". That grouping is needed for:
- The /triangular-cycles dashboard endpoint that aggregates per cycle
- The risk manager (Fase 9.3) which needs to count cycles in the
  drawdown/daily-loss bucket, not raw legs.
- The reconciler which sums the 3 legs into one cycle-level PnL.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Base,
    TriangularCycle,
    TriangularCycleLeg,
    TriangularCycleStatus,
)


def _leg(symbol: str, side: str, qty: Decimal) -> TriangularCycleLeg:
    """Build a leg with quantities serialised as strings (JSON-safe)."""
    return {
        "symbol": symbol,
        "side": side,
        "quantity": str(qty),
        "client_order_id": f"tri-test-{symbol.replace('/', '')}",
    }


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

    import app.services.tri_executor as tri_exec_mod
    monkeypatch.setattr(tri_exec_mod, "db", _Stub(factory))

    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_triangular_cycle_round_trip_insert_and_select(in_memory_db) -> None:
    """A cycle row + 3 leg rows insert and round-trip via SELECT."""
    tag = "abc1234"
    async with in_memory_db() as session:
        cyc = TriangularCycle(
            tag=tag,
            venue="binanceusdm",
            status=TriangularCycleStatus.NEW,
            legs=(
                _leg("USDT/BTC", "buy", Decimal("0.01")),
                _leg("BTC/ETH", "buy", Decimal("0.10")),
                _leg("ETH/USDT", "sell", Decimal("0.001")),
            ),
            total_quantity=Decimal("0.10"),
        )
        session.add(cyc)
        await session.commit()

    async with in_memory_db() as session:
        row = (
            await session.execute(
                select(TriangularCycle).where(TriangularCycle.tag == tag)
            )
        ).scalar_one()
        assert row.venue == "binanceusdm"
        assert row.status == TriangularCycleStatus.NEW
        assert len(row.legs) == 3
        assert row.legs[0]["symbol"] == "USDT/BTC"
        assert row.legs[2]["side"] == "sell"
        # Quantities are strings in JSON (Decimal precision preserved).
        assert Decimal(row.legs[0]["quantity"]) == Decimal("0.01")


@pytest.mark.asyncio
async def test_triangular_cycle_unique_tag_enforced(in_memory_db) -> None:
    """The cycle tag (6hex) is the SSOT cycle id - it must be UNIQUE."""
    tag = "dup0001"
    async with in_memory_db() as session:
        session.add(TriangularCycle(tag=tag, venue="binanceusdm"))
        await session.commit()

    with pytest.raises(Exception):
        async with in_memory_db() as session:
            session.add(TriangularCycle(tag=tag, venue="binanceusdm"))
            await session.commit()


@pytest.mark.asyncio
async def test_cycle_status_transitions_to_filled(in_memory_db) -> None:
    """NEW -> FILLED transition (Fase 9.3: executor flips status)."""
    tag = "fill001"
    async with in_memory_db() as session:
        session.add(TriangularCycle(tag=tag, venue="binanceusdm", status=TriangularCycleStatus.NEW))
        await session.commit()

    async with in_memory_db() as session:
        row = (
            await session.execute(select(TriangularCycle).where(TriangularCycle.tag == tag))
        ).scalar_one()
        row.status = TriangularCycleStatus.FILLED
        row.filled_at = datetime.now(UTC)
        row.realized_pnl_usdt = Decimal("0.42")
        await session.commit()

    async with in_memory_db() as session:
        row = (
            await session.execute(select(TriangularCycle).where(TriangularCycle.tag == tag))
        ).scalar_one()
        assert row.status == TriangularCycleStatus.FILLED
        # Compare via quantize() to absorb SQLite's NUMERIC truncation
        # noise (0.42 -> 0.419999999999999984 in float repr).
        assert (
            row.realized_pnl_usdt.quantize(Decimal("0.01"))
            == Decimal("0.42").quantize(Decimal("0.01"))
        )
        assert row.filled_at is not None


def test_triangular_cycle_status_enum_has_required_members() -> None:
    """Status enum needs all five lifecycle states wired (Fase 8.4 + 9.3)."""
    assert TriangularCycleStatus.NEW.value == "new"
    assert TriangularCycleStatus.EXECUTING.value == "executing"
    assert TriangularCycleStatus.FILLED.value == "filled"
    assert TriangularCycleStatus.UNWOUND.value == "unwound"
    assert TriangularCycleStatus.REJECTED.value == "rejected"
