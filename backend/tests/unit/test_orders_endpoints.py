"""Integration tests for /orders and /positions endpoints (Fase 4)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models import (
    Base,
    Opportunity,
    OpportunityStatus,
)


@pytest_asyncio.fixture
async def app_with_in_memory_db(monkeypatch: pytest.MonkeyPatch):
    """Replace db.session_factory with SQLite, seed an opportunity, return the app."""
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
        async def dispose(self):
            pass
    import app.models as models_mod
    monkeypatch.setattr(models_mod, "_db", _Stub(factory))
    # The proxy db.session_factory reads via _get_db() which reads the module
    # global, so the line above is enough. The service+endpoint modules
    # import `db` from app.models and reach the same proxy.

    # Reset the cached Pydantic settings so DRY_RUN is respected (default true).
    settings.DRY_RUN = True

    # Seed a recent NEW opportunity.
    async with factory() as session:
        session.add(Opportunity(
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
        ))
        await session.commit()

    # Import app inside the fixture so the monkeypatched db is in scope.
    from app.main import create_app
    app = create_app()
    yield app, factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_preview_returns_approved_with_sizing(app_with_in_memory_db) -> None:
    app, _ = app_with_in_memory_db
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/orders/preview", json={
            "asset": "BTC",
            "long_venue": "binanceusdm",
            "short_venue": "bybit",
            "notional_usd": "600",
            "entry_price_long": "60000",
            "entry_price_short": "60010",
            "atr_15m": "10",
        })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["approved"] is True
    assert body["opportunity_id"]
    # 600 USD / 60000 USD-per-BTC = 0.01 BTC each leg.
    assert abs(float(body["long_size_asset"]) - 0.01) < 1e-9
    assert abs(float(body["short_size_asset"]) - 0.01) < 1e-9


@pytest.mark.asyncio
async def test_preview_returns_404_when_no_new_opportunity(app_with_in_memory_db) -> None:
    app, _ = app_with_in_memory_db
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/orders/preview", json={
            "asset": "ETH",  # not in the seed
            "long_venue": "binanceusdm",
            "short_venue": "bybit",
            "notional_usd": "600",
            "entry_price_long": "3000",
        })
    assert r.status_code == 200
    body = r.json()
    assert body["approved"] is False
    assert "no NEW opportunity" in body["reason"]


@pytest.mark.asyncio
async def test_execute_requires_CONFIRM_token(app_with_in_memory_db) -> None:
    app, _ = app_with_in_memory_db
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/orders/execute", json={
            "asset": "BTC",
            "long_venue": "binanceusdm",
            "short_venue": "bybit",
            "notional_usd": "600",
            "entry_price_long": "60000",
            "entry_price_short": "60010",
            "atr_15m": "10",
            "confirmation": "yes",  # wrong
        })
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is False
    assert "CONFIRM" in body["error"]


@pytest.mark.asyncio
async def test_execute_happy_path_creates_position_and_persists_to_history(app_with_in_memory_db) -> None:
    app, factory = app_with_in_memory_db
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/orders/execute", json={
            "asset": "BTC",
            "long_venue": "binanceusdm",
            "short_venue": "bybit",
            "notional_usd": "600",
            "entry_price_long": "60000",
            "entry_price_short": "60010",
            "atr_15m": "10",
            "confirmation": "CONFIRM",
        })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["position_id"]
    assert body["long_order_id"]
    assert body["short_order_id"]

    # GET /positions returns it.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/positions")
    assert r.status_code == 200
    positions = r.json()
    assert len(positions) == 1
    assert positions[0]["id"] == body["position_id"]
    assert positions[0]["status"] == "open"
    assert abs(positions[0]["quantity"] - 0.01) < 1e-9


@pytest.mark.asyncio
async def test_positions_entry_spread_comes_from_linked_opportunity(app_with_in_memory_db) -> None:
    """Position.entry_spread_pct is derived from the linked Opportunity.spread_pct,
    not hard-coded to 0.0. Regression test for the Fase 5 carry-over.
    """
    app, factory = app_with_in_memory_db
    transport = ASGITransport(app=app)

    # Execute an order -> creates Position linked to the seeded Opportunity
    # (which has spread_pct=Decimal("20")).
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/orders/execute", json={
            "asset": "BTC",
            "long_venue": "binanceusdm",
            "short_venue": "bybit",
            "notional_usd": "600",
            "entry_price_long": "60000",
            "entry_price_short": "60010",
            "atr_15m": "10",
            "confirmation": "CONFIRM",
        })
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True

    # GET /positions should now report entry_spread_pct = 20.0, not 0.0.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/positions")
    assert r.status_code == 200
    positions = r.json()
    assert len(positions) == 1
    assert positions[0]["entry_spread_pct"] == 20.0, (
        f"expected entry_spread_pct derived from Opportunity.spread_pct (20.0); "
        f"got {positions[0]['entry_spread_pct']}"
    )


@pytest.mark.asyncio
async def test_execute_blocks_when_dry_run_false(app_with_in_memory_db, monkeypatch) -> None:
    app, _ = app_with_in_memory_db
    monkeypatch.setattr(settings, "DRY_RUN", False)
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/orders/execute", json={
            "asset": "BTC",
            "long_venue": "binanceusdm",
            "short_venue": "bybit",
            "notional_usd": "600",
            "entry_price_long": "60000",
            "entry_price_short": "60010",
            "confirmation": "CONFIRM",
        })
    assert r.status_code == 200
    assert "live trading not enabled" in r.json()["error"]
