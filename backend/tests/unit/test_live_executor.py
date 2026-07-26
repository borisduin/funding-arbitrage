"""Tests for the live trading executor (Fase 8.9).

These tests use ``unittest.mock`` to stand in for ccxt so we never
talk to a real exchange in CI. The mocks are shaped like the ccxt
response payloads (``id``, ``status``, ``average``, ``filled``,
``fee``) so the executor's parsing paths are exercised end-to-end.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Base,
    Opportunity,
    OpportunityStatus,
    Order,
    Position,
    PositionStatus,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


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

    import app.services.live_executor as live_mod
    monkeypatch.setattr(live_mod, "db", _Stub(factory))
    yield factory
    await engine.dispose()


def _build_opportunity(
    long_venue: str = "binanceusdm",
    short_venue: str = "bybit",
) -> Opportunity:
    return Opportunity(
        asset="BTC",
        long_venue=long_venue,
        short_venue=short_venue,
        long_symbol="BTC/USDT:USDT",
        short_symbol="BTC/USDT:USDT",
        long_funding_rate=Decimal("0.0001"),
        short_funding_rate=Decimal("0.0009"),
        spread_pct=Decimal("20"),
        net_apr_pct=Decimal("15"),
        min_volume_usd=Decimal("1000000"),
        status=OpportunityStatus.NEW,
        expires_at=datetime.now(UTC) + timedelta(hours=8),
    )


def _build_mock_exchange(
    ccxt_id: str,
    *,
    fill_status: str = "closed",
    fill_price: float = 60000.0,
) -> MagicMock:
    """Build a MagicMock that quacks like a ccxt Exchange instance."""
    client = MagicMock()
    client.id = ccxt_id
    client.create_order = MagicMock(return_value={
        "id": f"exch-order-{ccxt_id}",
        "status": "open",
        "price": fill_price,
        "average": None,
    })
    client.fetch_order = MagicMock(return_value={
        "id": f"exch-order-{ccxt_id}",
        "status": fill_status,
        "average": fill_price,
        "filled": 0.01,
        "fee": {"cost": 0.05, "currency": "USDT"},
    })
    client.cancel_order = MagicMock(return_value={"status": "canceled"})
    return client


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_executor_requires_api_keys_in_env(monkeypatch: pytest.MonkeyPatch, in_memory_db) -> None:
    """Without API keys the executor raises LiveTradingError, NOT a paper fallback."""
    from app.services.live_executor import LiveExecutor, LiveTradingError

    # Seed an opportunity.
    async with in_memory_db() as session:
        session.add(_build_opportunity())
        await session.commit()
        opp = (await session.execute(select(Opportunity))).scalars().first()
        opp_id = opp.id

    for key in ("BINANCE_API_KEY", "BINANCE_SECRET", "BYBIT_API_KEY", "BYBIT_SECRET"):
        monkeypatch.delenv(key, raising=False)

    exec = LiveExecutor(sandbox=True)
    with pytest.raises(LiveTradingError) as exc_info:
        await exec.place_delta_neutral(
            opportunity_id=opp_id, quantity=Decimal("0.01"), client_tag="t1",
        )
    assert "BINANCE_API_KEY" in str(exc_info.value)


@pytest.mark.asyncio
async def test_executor_happy_path_opens_position(monkeypatch: pytest.MonkeyPatch, in_memory_db) -> None:
    """Two legs submit, both fill, a Position row opens and the Opportunity flips EXECUTED."""
    from app.services.live_executor import LiveExecutor

    # Seed an opportunity.
    async with in_memory_db() as session:
        session.add(_build_opportunity())
        await session.commit()
        opp = (await session.execute(select(Opportunity))).scalars().first()
        opp_id = opp.id

    monkeypatch.setenv("BINANCE_API_KEY", "fake-key-long")
    monkeypatch.setenv("BINANCE_SECRET", "fake-secret-long")
    monkeypatch.setenv("BYBIT_API_KEY", "fake-key-short")
    monkeypatch.setenv("BYBIT_SECRET", "fake-secret-short")

    long_client = _build_mock_exchange("binanceusdm", fill_price=60000.0)
    short_client = _build_mock_exchange("bybit", fill_price=60010.0)

    with patch("app.services.live_executor.ccxt") as mock_ccxt:
        mock_ccxt.binanceusdm = MagicMock(return_value=long_client)
        mock_ccxt.bybit = MagicMock(return_value=short_client)

        exec = LiveExecutor(sandbox=True)
        await exec.place_delta_neutral(
            opportunity_id=opp_id,
            quantity=Decimal("0.01"),
            client_tag="t1",
        )

    # Both clients were called.
    assert long_client.create_order.called
    assert short_client.create_order.called
    # Two fetch_order polls (one per leg).
    assert long_client.fetch_order.called
    assert short_client.fetch_order.called

    # DB state: one Position OPEN, two Orders FILLED, Opportunity EXECUTED.
    async with in_memory_db() as session:
        opp = (await session.execute(select(Opportunity))).scalar_one()
        assert opp.status == OpportunityStatus.EXECUTED
        orders = (await session.execute(select(Order))).scalars().all()
        assert len(orders) == 2
        # SQLite returns StrEnum columns as the underlying string.
        assert all(o.status == "filled" for o in orders)
        assert all(o.is_paper is False for o in orders)
        positions = (await session.execute(select(Position))).scalars().all()
        assert len(positions) == 1
        pos = positions[0]
        assert pos.status == PositionStatus.OPEN
        assert pos.entry_price_long == Decimal("60000")
        assert pos.entry_price_short == Decimal("60010")


@pytest.mark.asyncio
async def test_executor_short_leg_failure_cancels_long(monkeypatch: pytest.MonkeyPatch, in_memory_db) -> None:
    """If the short leg submission raises, the long leg is cancelled and no Position opens."""
    from app.services.live_executor import LiveExecutor, LiveTradingError

    # Seed an opportunity.
    async with in_memory_db() as session:
        session.add(_build_opportunity())
        await session.commit()
        opp = (await session.execute(select(Opportunity))).scalars().first()
        opp_id = opp.id

    monkeypatch.setenv("BINANCE_API_KEY", "fake-key-long")
    monkeypatch.setenv("BINANCE_SECRET", "fake-secret-long")
    monkeypatch.setenv("BYBIT_API_KEY", "fake-key-short")
    monkeypatch.setenv("BYBIT_SECRET", "fake-secret-short")

    long_client = _build_mock_exchange("binanceusdm", fill_price=60000.0)
    short_client = _build_mock_exchange("bybit", fill_price=60010.0)
    short_client.create_order = MagicMock(side_effect=RuntimeError("exchange down"))

    with patch("app.services.live_executor.ccxt") as mock_ccxt:
        mock_ccxt.binanceusdm = MagicMock(return_value=long_client)
        mock_ccxt.bybit = MagicMock(return_value=short_client)

        exec = LiveExecutor(sandbox=True)
        with pytest.raises(LiveTradingError) as exc_info:
            await exec.place_delta_neutral(
                opportunity_id=opp_id, quantity=Decimal("0.01"), client_tag="t2",
            )
        assert "leg submission failed" in str(exc_info.value)

    # Long leg was cancelled, no Position opened.
    assert long_client.cancel_order.called
    async with in_memory_db() as session:
        positions = (await session.execute(select(Position))).scalars().all()
        assert positions == []
