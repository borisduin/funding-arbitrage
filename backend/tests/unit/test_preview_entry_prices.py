"""Regression tests for /orders/preview entry-price handling."""
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.orders as orders_mod
import app.services.execution as ex_mod
from app.core.config import settings
from app.models import Base, Opportunity, OpportunityStatus


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch):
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
    monkeypatch.setattr(ex_mod, "db", _Stub(factory))
    monkeypatch.setattr(orders_mod, "db", _Stub(factory))
    monkeypatch.setattr(settings, "DRY_RUN", True)
    yield factory
    await engine.dispose()


async def _seed_opp_async(factory):
    from datetime import datetime, timezone
    from decimal import Decimal
    async with factory() as s:
        o = Opportunity(
            asset="BTC", long_venue="binanceusdm", short_venue="bybit",
            long_symbol="BTC/USDT:USDT", short_symbol="BTC/USDT:USDT",
            long_funding_rate=Decimal("0.0001"), short_funding_rate=Decimal("0.0009"),
            spread_pct=Decimal("20"), net_apr_pct=Decimal("15"),
            min_volume_usd=Decimal("1000000"),
            status=OpportunityStatus.NEW,
            expires_at=datetime.now(timezone.utc),
        )
        s.add(o)
        await s.commit()
        return o.id


@pytest.mark.asyncio
async def test_preview_without_entry_prices_returns_clear_error(in_memory_db):
    from app.api.orders import OrderPreviewRequest, preview_order
    await _seed_opp_async(in_memory_db)
    req = OrderPreviewRequest(
        asset="BTC", long_venue="binanceusdm", short_venue="bybit",
        notional_usd=600.0,
    )  # no entry prices, no atr
    res = await preview_order(req)
    assert res.approved is False
    assert "entry_price" in (res.reason or "").lower(), f"expected entry price error, got: {res.reason!r}"


@pytest.mark.asyncio
async def test_preview_with_missing_entry_short_returns_clear_error(in_memory_db):
    from app.api.orders import OrderPreviewRequest, preview_order
    await _seed_opp_async(in_memory_db)
    req = OrderPreviewRequest(
        asset="BTC", long_venue="binanceusdm", short_venue="bybit",
        notional_usd=600.0, entry_price_long=60000.0,  # short missing
    )
    res = await preview_order(req)
    assert res.approved is False
    assert "entry_price" in (res.reason or "").lower()


@pytest.mark.asyncio
async def test_preview_with_valid_entry_prices_approves(in_memory_db):
    from app.api.orders import OrderPreviewRequest, preview_order
    await _seed_opp_async(in_memory_db)
    req = OrderPreviewRequest(
        asset="BTC", long_venue="binanceusdm", short_venue="bybit",
        notional_usd=600.0, entry_price_long=60000.0, entry_price_short=60010.0,
        atr_15m=10.0,
    )
    res = await preview_order(req)
    assert res.approved is True, f"expected approved, got: {res.reason!r}"
    assert res.long_size_asset is not None
    assert abs(float(res.long_size_asset) - 0.01) < 1e-9  # 600 / 60000
