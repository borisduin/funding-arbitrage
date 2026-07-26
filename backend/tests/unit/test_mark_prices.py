"""Tests for the MarkPriceService (ccxt-backed public mark prices)."""
import asyncio
import unittest.mock as _mock
from unittest.mock import patch

from app.services.mark_prices import (
    MarkPriceService,
    MarkPriceSnapshot,
)


def _make_ticker(last=None, bid=None, ask=None, mark=None, symbol="BTC/USDT:USDT"):
    return {"symbol": symbol, "last": last, "bid": bid, "ask": ask, "mark": mark, "info": {}}


def test_mark_price_snapshot_prefers_mark_over_last():
    snap = MarkPriceService.pick_reference_price(_make_ticker(last=64096.5, mark=64123.59))
    assert snap == 64123.59


def test_mark_price_snapshot_falls_back_to_last_when_no_mark():
    snap = MarkPriceService.pick_reference_price(_make_ticker(last=64096.5))
    assert snap == 64096.5


def test_mark_price_snapshot_returns_none_when_no_data():
    snap = MarkPriceService.pick_reference_price(_make_ticker(last=None, bid=None, ask=None, mark=None))
    assert snap is None


def test_cache_returns_fresh_within_ttl():
    svc = MarkPriceService(cache_ttl_seconds=2.0)
    fake_ticker = _make_ticker(last=64096.5)
    with patch("app.services.mark_prices._fetch_ticker_sync", return_value=fake_ticker) as m:
        p1 = svc.get_price("bybit", "BTC/USDT:USDT")
        p2 = svc.get_price("bybit", "BTC/USDT:USDT")
    assert p1 == 64096.5
    assert p2 == 64096.5
    assert m.call_count == 1, "cache should have prevented the second ccxt call"


def test_cache_expires_after_ttl():
    svc = MarkPriceService(cache_ttl_seconds=0.5)
    fake_ticker = _make_ticker(last=64096.5)
    clock = [0.0]
    time_mock = _mock.Mock(side_effect=lambda: clock[0])
    with patch("app.services.mark_prices.time.time", time_mock), patch("app.services.mark_prices._fetch_ticker_sync", return_value=fake_ticker) as m:
        clock[0] = 0.0
        svc.get_price("bybit", "BTC/USDT:USDT")  # miss
        clock[0] = 0.2
        svc.get_price("bybit", "BTC/USDT:USDT")  # hit
        clock[0] = 0.6
        svc.get_price("bybit", "BTC/USDT:USDT")  # expired
    assert m.call_count == 2


def test_get_price_async_returns_snapshot_with_bid_ask():
    async def run():
        svc = MarkPriceService(cache_ttl_seconds=5.0)
        fake_ticker = _make_ticker(last=64096.5, bid=64096.0, ask=64096.1, mark=64123.59)
        with patch("app.services.mark_prices._fetch_ticker_sync", return_value=fake_ticker):
            snap = await svc.get_price_async("bybit", "BTC/USDT:USDT")
        return snap
    snap = asyncio.run(run())
    assert isinstance(snap, MarkPriceSnapshot)
    assert snap.venue == "bybit"
    assert snap.symbol == "BTC/USDT:USDT"
    assert snap.last == 64096.5
    assert snap.bid == 64096.0
    assert snap.ask == 64096.1
    assert snap.mark == 64123.59
    assert snap.reference_price == 64123.59


def test_venue_id_resolved():
    assert MarkPriceService.resolve_ccxt_exchange_id("kucoin") == "kucoinfutures"
    assert MarkPriceService.resolve_ccxt_exchange_id("kraken") == "krakenfutures"
    assert MarkPriceService.resolve_ccxt_exchange_id("bybit") == "bybit"
    assert MarkPriceService.resolve_ccxt_exchange_id("hyperliquid") == "hyperliquid"


def test_get_price_async_returns_none_when_ccxt_fails():
    async def run():
        svc = MarkPriceService(cache_ttl_seconds=5.0)
        with patch("app.services.mark_prices._fetch_ticker_sync", side_effect=Exception("network error")):
            snap = await svc.get_price_async("bybit", "BTC/USDT:USDT")
        return snap
    snap = asyncio.run(run())
    assert snap is None
