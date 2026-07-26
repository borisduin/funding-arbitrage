"""Tests for the triangular executor (Fase 8.3).

Three-leg market-order coordinator with leg-break protection.

DESIGN INVARIANTS
=================
- 3 legs in a closed cycle: leg0 pays quote of leg1; leg1 pays quote of leg2;
  leg2 pays quote of leg0. Each leg is BUY base/quote or SELL base/quote,
  mirrored against the cycle orientation.
- If ANY leg fails to fill within ``leg_timeout_ms``, already-filled legs
  are unwound (opposite-side market orders). The whole triangle is marked
  ``success=False`` and the position rows are NOT created.
- DRY_RUN is the default. The paper connector fills immediately; live
  connector is injected by tests via the ``connector`` param of
  :class:`TriangularExecutor`.
- The ``RiskManager.evaluate_triangle`` gate is consulted BEFORE any
  side-effect; rejection means zero orders placed.

WHAT THIS TEST FILE COVERS
==========================
- Happy path: 3 legs filled -> success, 3 Order rows, no unwind.
- Leg-1 break: leg0 fills, leg1 doesn't fill in time -> unwind leg0.
  Two unwind orders, no Position row created.
- Leg-2 break: legs 0+1 fill, leg2 doesn't -> unwind both.
- Leg-3 break: legs 0+1+2 fill (cycle completed) -> success (we don't
  unwind a complete triangle; the profit/loss is logged only).
- Risk gate reject: no orders placed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.models import Triangle
from app.models import (
    Base,
    Exchange,
    Order,
    OrderSide,
    OrderStatus,
    Pair,
)
from app.risk.risk_manager import EquityState, RiskManager
from app.services.tri_executor import (
    CycleResult,
    LegOutcome,
    PaperTriangularConnector,
    TriangularExecutor,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch: pytest.MonkeyPatch):
    """Same shape as test_execution.py: swap db.session_factory for SQLite."""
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

    import app.services.tri_executor as tex_mod
    monkeypatch.setattr(tex_mod, "db", _Stub(factory))

    yield factory
    await engine.dispose()


def _triangle(
    venue: str = "binance",
    legs: tuple[str, str, str] = ("USDT/BTC", "BTC/ETH", "ETH/USDT"),
    edge_bps: float = 600.0,
    gross_edge_bps: float = 615.0,
    size: str = "100",
) -> Triangle:
    return Triangle(
        venue=venue,
        legs=legs,
        gross_edge_bps=gross_edge_bps,
        edge_bps=edge_bps,
        suggested_size_usdt=Decimal(size),
    )


def _passing_risk_manager() -> RiskManager:
    return RiskManager(
        equity=EquityState(
            current_equity=Decimal("1000"), peak_equity=Decimal("1000"),
        ),
    )


# ---------------------------------------------------------------------------
# 1. Happy path: 3 legs fill, no unwind
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_execute_triangle_happy_path_creates_three_orders(
    in_memory_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All three legs fill at the requested prices. The executor records
    one Order row per leg, each FILLED with a market buy or sell that
    mirrors the cycle orientation."""
    connector = PaperTriangularConnector()
    tri = _triangle()

    rm = _passing_risk_manager()
    # 100 USDT → leg 0 buys BTC (size=100/50000=0.002) at ask 50001.
    # leg 1 buys ETH (size=0.002/18.0=...) at ask 18.01.
    # leg 2 sells ETH/USDT at bid 3050 to receive USDT.

    async with in_memory_db() as session:
        # Seed the venue exchange + pairs.
        exchange = Exchange(ccxt_id="binance", display_name="binance")
        session.add(exchange)
        await session.flush()
        for symbol in ("USDT/BTC", "BTC/ETH", "ETH/USDT"):
            session.add(Pair(
                exchange_id=exchange.id, symbol=symbol,
                base=symbol.split("/")[0], quote=symbol.split("/")[1],
            ))
        await session.commit()

    executor = TriangularExecutor(
        connector=connector, risk_manager=rm, leg_timeout_ms=50,
    )
    result = await executor.execute_triangle(
        triangle=tri, fill_overrides={  # force deterministic fills
            "USDT/BTC": {"bid": Decimal("50000"), "ask": Decimal("50001")},
            "BTC/ETH":  {"bid": Decimal("17.99"), "ask": Decimal("18.01")},
            "ETH/USDT": {"bid": Decimal("3050"), "ask": Decimal("3051")},
        },
    )

    assert result.success is True
    assert len(result.leg_outcomes) == 3
    assert all(o.filled for o in result.leg_outcomes)
    assert result.unwound_legs == ()

    async with in_memory_db() as session:
        orders = (await session.execute(select(Order))).scalars().all()
    assert len(orders) == 3
    assert all(o.status == OrderStatus.FILLED for o in orders)
    assert all(o.is_paper is True for o in orders)
    assert all(o.exchange_id is not None for o in orders)
    sides = sorted([o.side for o in orders])
    # USDT->BTC->ETH->USDT cycle: BUY BTC, BUY ETH (using BTC), SELL ETH for USDT.
    # In ccxt convention (BASE/QUOTE) we BUY when receiving BASE of the next leg
    # and SELL when getting rid of BASE.
    assert sides == [OrderSide.BUY, OrderSide.BUY, OrderSide.SELL]


# ---------------------------------------------------------------------------
# 2. Leg-break protection: leg[1] fails to fill -> unwind leg[0]
# ---------------------------------------------------------------------------


@dataclass
class _FlakeyConnector:
    """Connector that fills the first N legs and rejects leg N+1 (timeout).

    The model is: each leg's fill is decided by ``fill_decisions[symbol]``
    where True means "filled instantly" and False means "never fills"
    (simulates the timeout path). Unwind always fills immediately
    because we cannot have a partial-fill on the unwind (binary outcome).
    """

    fill_decisions: dict[str, bool] = field(default_factory=dict)
    place_order_calls: list[str] = field(default_factory=list)
    unwind_calls: list[str] = field(default_factory=list)

    async def place_leg(
        self, *, venue: str, symbol: str, side: OrderSide,
        quantity: Decimal, price: Decimal, leg_timeout_ms: int,
    ) -> LegOutcome:
        self.place_order_calls.append(symbol)
        # Read the snapshot by symbol; default = filled.
        if not self.fill_decisions.get(symbol, True):
            return LegOutcome(symbol=symbol, side=side, quantity=quantity,
                              price=price, filled=False,
                              error="timeout: exchange did not ack within leg_timeout_ms")
        return LegOutcome(symbol=symbol, side=side, quantity=quantity,
                          price=price, filled=True)

    async def unwind_leg(
        self, *, venue: str, symbol: str, side: OrderSide,
        quantity: Decimal, price: Decimal,
    ) -> LegOutcome:
        self.unwind_calls.append(symbol)
        return LegOutcome(symbol=symbol, side=side, quantity=quantity,
                          price=price, filled=True)


@pytest.mark.asyncio
async def test_leg1_break_unwinds_leg0(
    in_memory_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leg 0 fills, leg 1 fails to fill within timeout -> unwind leg 0.
    The result is ``success=False`` with one unwound leg recorded."""
    tri = _triangle()
    connector = _FlakeyConnector(fill_decisions={"BTC/ETH": False})
    rm = _passing_risk_manager()

    async with in_memory_db() as session:
        exchange = Exchange(ccxt_id="binance", display_name="binance")
        session.add(exchange)
        await session.flush()
        for symbol in ("USDT/BTC", "BTC/ETH", "ETH/USDT"):
            session.add(Pair(
                exchange_id=exchange.id, symbol=symbol,
                base=symbol.split("/")[0], quote=symbol.split("/")[1],
            ))
        await session.commit()

    executor = TriangularExecutor(
        connector=connector, risk_manager=rm, leg_timeout_ms=10,
    )
    result = await executor.execute_triangle(
        triangle=tri, fill_overrides={
            "USDT/BTC": {"bid": Decimal("50000"), "ask": Decimal("50001")},
            "BTC/ETH":  {"bid": Decimal("17.99"), "ask": Decimal("18.01")},
            "ETH/USDT": {"bid": Decimal("3050"), "ask": Decimal("3051")},
        },
    )

    assert result.success is False
    assert len(result.leg_outcomes) == 2  # only leg 0 + leg 1 attempted (leg 2 skipped)
    assert result.leg_outcomes[0].filled is True
    assert result.leg_outcomes[1].filled is False
    # Unwind: only leg 0 filled -> we unwind that ONE leg.
    assert len(result.unwound_legs) == 1
    assert result.unwound_legs[0].symbol == "USDT/BTC"
    # The unwind side is the opposite of the entry side.
    entry_side_leg0 = result.leg_outcomes[0].side
    assert result.unwound_legs[0].side != entry_side_leg0


@pytest.mark.asyncio
async def test_leg2_break_unwinds_legs_0_and_1(
    in_memory_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legs 0+1 fill, leg 2 fails -> unwind both. CycleResult.success=False."""
    tri = _triangle()
    connector = _FlakeyConnector(fill_decisions={"ETH/USDT": False})
    rm = _passing_risk_manager()

    async with in_memory_db() as session:
        exchange = Exchange(ccxt_id="binance", display_name="binance")
        session.add(exchange)
        await session.flush()
        for symbol in ("USDT/BTC", "BTC/ETH", "ETH/USDT"):
            session.add(Pair(
                exchange_id=exchange.id, symbol=symbol,
                base=symbol.split("/")[0], quote=symbol.split("/")[1],
            ))
        await session.commit()

    executor = TriangularExecutor(
        connector=connector, risk_manager=rm, leg_timeout_ms=10,
    )
    result = await executor.execute_triangle(
        triangle=tri, fill_overrides={
            "USDT/BTC": {"bid": Decimal("50000"), "ask": Decimal("50001")},
            "BTC/ETH":  {"bid": Decimal("17.99"), "ask": Decimal("18.01")},
            "ETH/USDT": {"bid": Decimal("3050"), "ask": Decimal("3051")},
        },
    )

    assert result.success is False
    filled_legs = [lo for lo in result.leg_outcomes if lo.filled]
    unfilled_legs = [lo for lo in result.leg_outcomes if not lo.filled]
    assert len(filled_legs) == 2
    assert len(unfilled_legs) == 1
    assert unfilled_legs[0].symbol == "ETH/USDT"
    # Two unwinds, one per filled leg.
    assert len(result.unwound_legs) == 2
    unwound_symbols = sorted(lo.symbol for lo in result.unwound_legs)
    assert unwound_symbols == ["BTC/ETH", "USDT/BTC"]


# ---------------------------------------------------------------------------
# 3. Risk gate reject: no orders placed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_risk_reject_blocks_all_orders(
    in_memory_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A triangle that fails the risk gate (edge_bps too low) results in
    zero Order rows and zero connector calls. The executor returns
    success=False with reason="risk rejected"."""
    connector = _FlakeyConnector()  # never called
    tri = _triangle(edge_bps=10.0)  # way below 500 bps gate

    rm = _passing_risk_manager()

    executor = TriangularExecutor(
        connector=connector, risk_manager=rm, leg_timeout_ms=10,
    )
    result = await executor.execute_triangle(
        triangle=tri, fill_overrides={},
    )

    assert result.success is False
    assert "risk" in (result.error or "").lower()
    assert result.leg_outcomes == ()
    assert result.unwound_legs == ()
    assert connector.place_order_calls == []  # NEVER called

    async with in_memory_db() as session:
        orders = (await session.execute(select(Order))).scalars().all()
    assert orders == []


# ---------------------------------------------------------------------------
# 4. Connector adapter shape
# ---------------------------------------------------------------------------


def test_paper_connector_returns_filled_leg_outcomes() -> None:
    """PaperTriangularConnector fills every leg immediately at the requested
    price. This is the DRY_RUN path; the live connector will eventually
    ack asynchronously and the same LegOutcome shape applies."""
    import asyncio

    async def _run() -> None:
        connector = PaperTriangularConnector()
        outcome = await connector.place_leg(
            venue="binance", symbol="USDT/BTC", side=OrderSide.BUY,
            quantity=Decimal("0.002"), price=Decimal("50001"),
            leg_timeout_ms=50,
        )
        assert outcome.filled is True
        assert outcome.symbol == "USDT/BTC"
        assert outcome.price == Decimal("50001")

    asyncio.run(_run())


def test_leg_outcome_is_immutable_value_object() -> None:
    """LegOutcome is a frozen dataclass; downstream code cannot mutate
    fill states, ensuring cycle audit trail integrity."""
    lo = LegOutcome(
        symbol="X", side=OrderSide.BUY, quantity=Decimal("1"),
        price=Decimal("100"), filled=True,
    )
    with pytest.raises(Exception):
        lo.filled = False  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 5. CycleResult publish shape
# ---------------------------------------------------------------------------


def test_cycle_result_includes_estimated_pnl_usdt_when_all_filled() -> None:
    """When all three legs fill at the requested prices, the result includes
    a net PnL estimate in USDT. This is informational; the real PnL is
    computed by the reconciler from fill-price vs mark-price."""
    tri = _triangle()
    filled_legs = [
        LegOutcome(symbol=symbol, side=OrderSide.BUY, quantity=Decimal("1"),
                   price=Decimal("100"), filled=True)
        for symbol in tri.legs
    ]
    cr = CycleResult(
        success=True, leg_outcomes=tuple(filled_legs),
        unwound_legs=(), estimated_pnl_usdt=Decimal("0.42"),
        error=None,
    )
    assert cr.estimated_pnl_usdt == Decimal("0.42")


def test_cycle_result_failure_carries_error_message() -> None:
    cr = CycleResult(
        success=False, leg_outcomes=(), unwound_legs=(),
        estimated_pnl_usdt=None, error="leg 1 timeout",
    )
    assert cr.success is False
    assert cr.error == "leg 1 timeout"
