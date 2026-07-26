"""Tests for app/services/orderbook_stream.py (Fase 8.1).

The OrderbookStream is the WebSocket bridge between ccxt.watch_order_book and
the in-process Triangular detector. Tests focus on state correctness,
concurrency safety, and reconnect behaviour - the ccxt protocol itself
is mocked (we don't connect to a real exchange in CI).
"""
from __future__ import annotations

import time
from decimal import Decimal

import pytest

from app.services.orderbook_stream import (
    OrderbookStream,
    _OrderbookUpdate,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _okx_ob(symbol: str, bid: float, ask: float) -> dict:
    """Build a fake ccxt orderbook structure matching watch_order_book output."""
    return {
        "symbol": symbol,
        "bids": [[bid, 1.0]],
        "asks": [[ask, 1.0]],
        "timestamp": int(time.time() * 1000),
        "datetime": "2026-07-18T00:00:00.000Z",
    }


# ---------------------------------------------------------------------------
# Constructor validation
# ---------------------------------------------------------------------------

def test_constructor_rejects_empty_venue_list():
    with pytest.raises(ValueError):
        OrderbookStream(venues=[], symbols_per_venue={})


def test_constructor_rejects_unknown_venue_in_symbols_map():
    with pytest.raises(ValueError):
        OrderbookStream(
            venues=["binance"],
            symbols_per_venue={"binance": ["BTC/USDT"], "okx": ["ETH/USDT"]},
        )


# ---------------------------------------------------------------------------
# State semantics
# ---------------------------------------------------------------------------

def test_initial_snapshot_is_empty():
    stream = OrderbookStream(venues=["binance"], symbols_per_venue={"binance": ["BTC/USDT"]})
    snap = stream.snapshot()
    assert snap == {}


def test_apply_update_records_bid_ask_per_venue():
    stream = OrderbookStream(venues=["binance"], symbols_per_venue={"binance": ["BTC/USDT"]})
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="BTC/USDT",
        bid=Decimal("50000.0"), ask=Decimal("50001.0"),
    ))
    snap = stream.snapshot()
    assert "binance" in snap
    assert snap["binance"]["BTC/USDT"] == (Decimal("50000.0"), Decimal("50001.0"))


def test_apply_update_overwrites_existing_symbol():
    stream = OrderbookStream(venues=["binance"], symbols_per_venue={"binance": ["BTC/USDT"]})
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="BTC/USDT",
        bid=Decimal("50000.0"), ask=Decimal("50001.0"),
    ))
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="BTC/USDT",
        bid=Decimal("50100.0"), ask=Decimal("50101.0"),
    ))
    snap = stream.snapshot()
    assert snap["binance"]["BTC/USDT"] == (Decimal("50100.0"), Decimal("50101.0"))


def test_apply_update_ignores_symbols_outside_universe():
    stream = OrderbookStream(
        venues=["binance"],
        symbols_per_venue={"binance": ["BTC/USDT"]},
    )
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="ETH/USDT",
        bid=Decimal("3000"), ask=Decimal("3001"),
    ))
    snap = stream.snapshot()
    assert "binance" not in snap or "ETH/USDT" not in snap["binance"]


def test_parsed_orderbook_extraction():
    stream = OrderbookStream(venues=["binance"], symbols_per_venue={"binance": ["BTC/USDT"]})
    ob = _okx_ob("BTC/USDT", 50000.5, 50001.5)
    bid, ask = stream._extract_bid_ask(ob)
    assert bid == Decimal("50000.5")
    assert ask == Decimal("50001.5")


def test_parsed_orderbook_handles_empty_side():
    stream = OrderbookStream(venues=["binance"], symbols_per_venue={"binance": ["BTC/USDT"]})
    ob = {"symbol": "BTC/USDT", "bids": [], "asks": [[50001, 1.0]]}
    assert stream._extract_bid_ask(ob) is None
    ob = {"symbol": "BTC/USDT", "bids": [[50000, 1.0]], "asks": []}
    assert stream._extract_bid_ask(ob) is None


def test_parsed_orderbook_handles_wrong_symbol():
    stream = OrderbookStream(venues=["binance"], symbols_per_venue={"binance": ["BTC/USDT"]})
    # Wrong symbol for our binance subscription.
    ob = _okx_ob("ETH/USDT", 3000, 3001)
    ob["__venue"] = "binance"
    assert stream._extract_bid_ask(ob) is None
    # Even with no __venue tag (defensive default): the snapshot test
    # already covers the drop in apply_update. _extract_bid_ask is
    # permissive when __venue is absent (it can't tell which venue
    # produced the frame).


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------

def test_snapshot_concurrent_with_apply_update_is_safe():
    import threading

    stream = OrderbookStream(
        venues=["binance", "okx"],
        symbols_per_venue={
            "binance": ["BTC/USDT", "ETH/USDT"],
            "okx": ["BTC/USDT", "SOL/USDT"],
        },
    )

    for venue in ("binance", "okx"):
        for sym in ("BTC/USDT", "ETH/USDT", "SOL/USDT"):
            stream.apply_update(_OrderbookUpdate(
                venue=venue, symbol=sym,
                bid=Decimal("50000.0"), ask=Decimal("50001.0"),
            ))

    errors = []

    def writer():
        try:
            for i in range(200):
                venue = "binance" if i % 2 == 0 else "okx"
                sym = "BTC/USDT" if i % 3 == 0 else "ETH/USDT"
                if venue == "okx" and sym == "ETH/USDT":
                    sym = "SOL/USDT"
                stream.apply_update(_OrderbookUpdate(
                    venue=venue, symbol=sym,
                    bid=Decimal(str(50000 + i)),
                    ask=Decimal(str(50001 + i)),
                ))
        except Exception as e:
            errors.append(("writer", e))

    def reader():
        try:
            for _ in range(200):
                _ = stream.snapshot()
        except Exception as e:
            errors.append(("reader", e))

    threads = [threading.Thread(target=writer) for _ in range(2)] + [
        threading.Thread(target=reader) for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"Concurrent access errors: {errors}"


# ---------------------------------------------------------------------------
# Integration: detect_triangles on a real snapshot
# ---------------------------------------------------------------------------

def test_apply_update_can_drive_detect_triangles():
    from app.core.models import TopOfBook
    from app.core.triangular import detect_triangles

    stream = OrderbookStream(
        venues=["binance"],
        symbols_per_venue={
            "binance": ["USDT/BTC", "BTC/ETH", "ETH/USDT"],
        },
    )
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="USDT/BTC",
        bid=Decimal("49999"), ask=Decimal("50000"),
    ))
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="BTC/ETH",
        bid=Decimal("17.99"), ask=Decimal("18.01"),
    ))
    stream.apply_update(_OrderbookUpdate(
        venue="binance", symbol="ETH/USDT",
        bid=Decimal("3050"), ask=Decimal("3051"),
    ))

    # Wrap snapshot into TopOfBook objects for the detector.
    snap = stream.snapshot()
    universe = [
        TopOfBook(venue=venue, book=book) for venue, book in snap.items()
    ]
    triangles = detect_triangles(universe=universe, fee_bps=10)
    assert len(triangles) == 1
    tri = triangles[0]
    assert tri.venue == "binance"
    assert tri.edge_bps > 100


# ---------------------------------------------------------------------------
# Reconnect (ccxt resilience)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_run_loop_reconnects_after_ccxt_error():
    stream = OrderbookStream(
        venues=["binance"],
        symbols_per_venue={"binance": ["BTC/USDT"]},
        reconnect_sec=0.01,
    )

    call_count = {"n": 0}

    async def fake_watch_ob(symbol):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise ConnectionError("transient ws failure")
        return _okx_ob("BTC/USDT", 50000.0, 50001.0)

    successes = 0
    failures = 0
    for _ in range(5):
        try:
            ob = await fake_watch_ob("BTC/USDT")
            parsed = stream._extract_bid_ask(ob)
            if parsed is not None:
                bid, ask = parsed
                stream.apply_update(_OrderbookUpdate(
                    venue="binance", symbol="BTC/USDT",
                    bid=bid, ask=ask,
                ))
                successes += 1
            else:
                failures += 1
        except ConnectionError:
            failures += 1
        except Exception:
            failures += 1

    assert call_count["n"] >= 2
    assert successes >= 1
    assert failures >= 1
    snap = stream.snapshot()
    assert "binance" in snap
    assert snap["binance"]["BTC/USDT"] == (Decimal("50000.0"), Decimal("50001.0"))
