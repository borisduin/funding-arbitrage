"""Tests for the live Binance triangular connector (Fase 9.2).

We mock ccxt so no real network call is made. The connector has to:
- place 3 market orders via ccxt.async_support.binanceusdm.create_order
- await each leg with a tight timeout
- on timeout/exception, call cancel_order or place the unwind
- mark each LegOutcome with filled=True only if the exchange ack'd

The Protocol defined in tri_executor.py is the contract. If a future
exchange connector is added (Bybit/OKX), the same shape applies.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import OrderSide


def _make_exchange(create_order_impl=None, cancel_order_impl=None):
    """Return a Mock exchange object with create_order / cancel_order.

    ``create_order_impl`` is an async callable returning a dict; the
    default simulates a fully-filled market order. ccxt's create_order
    is async, so we register it via ``AsyncMock(side_effect=...)`` which
    turns the dict into a coroutine automatically.
    """
    ex = MagicMock()
    ex.create_order = AsyncMock(
        side_effect=create_order_impl
        or _default_create_order
    )
    ex.cancel_order = AsyncMock(
        side_effect=cancel_order_impl
        or _default_cancel_order
    )
    return ex


async def _default_create_order(*a, **kw):
    return {"id": "ex-order-id", "status": "filled", "filled": 1.0, "average": 100.0}


async def _default_cancel_order(*a, **kw):
    return {"id": "ex-order-id", "status": "cancelled"}


def _kwargs_kwargs() -> dict:
    """Build the kwargs the executor hands to place_leg."""
    return dict(
        venue="binanceusdm",
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        quantity=Decimal("0.01"),
        price=Decimal("65000"),
        leg_timeout_ms=250,
    )


@pytest.mark.asyncio
async def test_place_leg_returns_filled_outcome_on_success() -> None:
    from app.services.tri_live_connector import BinanceTriangularConnector

    ex = _make_exchange()
    conn = BinanceTriangularConnector(exchange=ex)

    outcome = await conn.place_leg(**_kwargs_kwargs())

    assert outcome.filled is True
    assert outcome.error is None
    assert outcome.symbol == "BTC/USDT:USDT"
    assert ex.create_order.await_count == 1
    args, kwargs = ex.create_order.call_args
    assert kwargs["type"] == "market"
    assert kwargs["side"] == "buy"
    assert Decimal(str(kwargs["amount"])) == Decimal("0.01")
    # client_order_id is mandatory (idempotency)
    assert "clientOrderId" in kwargs["params"]


@pytest.mark.asyncio
async def test_place_leg_unfilled_when_create_order_raises_timeout() -> None:
    from app.services.tri_live_connector import BinanceTriangularConnector

    async def boom(*a, **kw):
        raise asyncio.TimeoutError("exchange ack timeout")

    ex = _make_exchange(create_order_impl=boom)
    conn = BinanceTriangularConnector(exchange=ex)

    outcome = await conn.place_leg(**_kwargs_kwargs())

    assert outcome.filled is False
    assert outcome.error is not None
    assert "timeout" in outcome.error.lower()


@pytest.mark.asyncio
async def test_place_leg_unfilled_when_create_order_raises_generic_exception() -> None:
    from app.services.tri_live_connector import BinanceTriangularConnector

    async def boom(*a, **kw):
        raise RuntimeError("network down")

    ex = _make_exchange(create_order_impl=boom)
    conn = BinanceTriangularConnector(exchange=ex)

    outcome = await conn.place_leg(**_kwargs_kwargs())

    assert outcome.filled is False
    assert "network down" in outcome.error


@pytest.mark.asyncio
async def test_unwind_leg_places_opposite_side_with_market_order() -> None:
    """Unwind must place a SELL when the filled leg was a BUY."""
    from app.services.tri_live_connector import BinanceTriangularConnector

    ex = _make_exchange()
    conn = BinanceTriangularConnector(exchange=ex)

    outcome = await conn.unwind_leg(
        venue="binanceusdm", symbol="BTC/USDT:USDT", side=OrderSide.SELL,
        quantity=Decimal("0.01"), price=Decimal("65000"),
    )

    assert outcome.filled is True
    args, kwargs = ex.create_order.call_args
    assert kwargs["side"] == "buy"  # opposite of SELL = BUY for the unwind


@pytest.mark.asyncio
async def test_unwind_leg_unfilled_when_exchange_rejects() -> None:
    """If unwind itself fails, return unfilled so the executor can flag."""
    from app.services.tri_live_connector import BinanceTriangularConnector

    async def boom(*a, **kw):
        raise RuntimeError("exchange temporarily unavailable")

    ex = _make_exchange(create_order_impl=boom)
    conn = BinanceTriangularConnector(exchange=ex)

    outcome = await conn.unwind_leg(
        venue="binanceusdm", symbol="BTC/USDT:USDT", side=OrderSide.SELL,
        quantity=Decimal("0.01"), price=Decimal("65000"),
    )

    assert outcome.filled is False
    assert "temporarily unavailable" in outcome.error


@pytest.mark.asyncio
async def test_place_leg_runs_in_binanceusdm_only_for_binance_venue() -> None:
    """The connector rejects venues it doesn't support (defense in depth)."""
    from app.services.tri_live_connector import BinanceTriangularConnector

    ex = _make_exchange()
    conn = BinanceTriangularConnector(exchange=ex)

    bad = _kwargs_kwargs()
    bad["venue"] = "bybit"
    outcome = await conn.place_leg(**bad)

    assert outcome.filled is False
    assert "not supported" in (outcome.error or "").lower()
    assert ex.create_order.await_count == 0


@pytest.mark.asyncio
async def test_leg_timeout_is_respected_when_exchange_hangs() -> None:
    """If create_order hangs forever, the connector must not exceed leg_timeout_ms."""
    import time

    from app.services.tri_live_connector import BinanceTriangularConnector

    async def hang(*a, **kw):
        await asyncio.sleep(10)  # never returns

    ex = _make_exchange(create_order_impl=hang)
    conn = BinanceTriangularConnector(exchange=ex)

    t0 = time.perf_counter()
    kwargs = _kwargs_kwargs()
    kwargs["leg_timeout_ms"] = 50  # override default
    outcome = await conn.place_leg(**kwargs)
    elapsed = time.perf_counter() - t0

    assert outcome.filled is False
    assert elapsed < 1.0  # 50ms ceiling, with generous test slack
