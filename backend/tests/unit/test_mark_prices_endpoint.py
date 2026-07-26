"""Integration tests for GET /api/mark-prices."""
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.mark_prices as mp_mod
from app.main import app


@pytest.mark.asyncio
async def test_mark_prices_endpoint_returns_snapshots_for_both_venues():
    fake_long = mp_mod.MarkPriceSnapshot(venue="binanceusdm", ccxt_id="binanceusdm", symbol="BTC/USDT:USDT", last=64096.5, bid=64096.0, ask=64096.1, mark=64123.59, reference_price=64123.59, ts=0.0)
    fake_short = mp_mod.MarkPriceSnapshot(venue="bybit", ccxt_id="bybit", symbol="BTC/USDT:USDT", last=64097.0, bid=64096.8, ask=64097.1, mark=64123.70, reference_price=64123.70, ts=0.0)

    async def fake_many(_self, _reqs):
        return [fake_long, fake_short]

    with patch.object(mp_mod.MarkPriceService, "get_many_async", fake_many):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            r = await ac.get("/mark-prices", params={
                "long_venue": "binanceusdm",
                "short_venue": "bybit",
                "symbol": "BTC/USDT:USDT",
            })
    assert r.status_code == 200, r.text
    data = r.json()
    assert "long" in data and "short" in data
    assert data["long"]["last"] == 64096.5
    assert data["short"]["reference_price"] == 64123.70
    assert data["symbol"] == "BTC/USDT:USDT"


@pytest.mark.asyncio
async def test_mark_prices_endpoint_requires_venues():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/mark-prices", params={"symbol": "BTC/USDT:USDT"})
    assert r.status_code == 422
