"""Tests for app/core/triangular.py (Fase 8.0 - pure detection)."""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.models import TopOfBook, Triangle
from app.core.triangular import (
    TRIANGULAR_FEE_BPS_DEFAULT,
    detect_triangles,
    triangular_edge_bps,
)


def test_empty_universe_returns_no_triangles():
    assert detect_triangles(universe=[], fee_bps=10) == ()


def test_only_one_symbol_returns_no_triangles():
    top = TopOfBook(
        venue="binance",
        book={"BTC/USDT": (Decimal("50000.0"), Decimal("50001.0"))},
    )
    assert detect_triangles(universe=[top], fee_bps=10) == ()


def test_two_pairs_no_closed_cycle():
    """Need at least 3 pairs forming a closed loop on the base/quote graph.
    Two pairs (even sharing assets) cannot close a triangle."""
    top = TopOfBook(
        venue="binance",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "ETH/BTC":  (Decimal("17.99"), Decimal("18.01")),
        },
    )
    assert detect_triangles(universe=[top], fee_bps=10) == ()


def test_profitable_cycle_emitted_with_correct_edge():
    """Triangular cycle USDT -> BTC -> ETH -> USDT with hand-picked numbers
    that produce a > 100 bps net edge.

    Three pairs share the USDT/BTC/ETH asset graph:
      USDT/BTC  bid=49999 ask=50000   (we buy 1 BTC paying 50000 USDT)
      BTC/ETH   bid=17.99 ask=18.01  (we sell 1 BTC receiving 17.99 ETH)
      ETH/USDT  bid=3050   ask=3051   (we sell 1 ETH receiving 3050 USDT)

    Per 1 USDT invested:
      leg 0: pay 50000 USDT per 1 BTC bought -> 1/50000 BTC per USDT = 2e-5 BTC
      leg 1: 2e-5 BTC * 17.99 ETH/BTC bid = 3.598e-4 ETH
      leg 2: 3.598e-4 ETH * 3050 USDT/ETH bid = 1.097 USDT
    Final: 1.097 USDT per 1 USDT input. Cycle ratio 1.097 = +9.7% gross = +970 bps gross.
    Net after 3 legs * 10 bps fee = 970 - 30 = 940 bps.

    (Note: the gain formula in the impl is bid_legs[1] * bid_legs[2] / ask_legs[0]
    but with the choice orientation matching the topology. Specifically,
    leg0 = (USDT, BTC), leg1 = (BTC, ETH), leg2 = (ETH, USDT). ask_leg0 = bid price
    of USDT/BTC = 50000. bid_leg1 = bid of BTC/ETH = 17.99 (ETH per 1 BTC). bid_leg2 =
    bid of ETH/USDT = 3050 (USDT per 1 ETH). gain = 17.99 * 3050 / 50000 = 54870/50000
    = 1.097 -> +970 bps gross, 940 net.)"""
    top = TopOfBook(
        venue="binance",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "BTC/ETH":  (Decimal("17.99"),  Decimal("18.01")),
            "ETH/USDT": (Decimal("3050"),   Decimal("3051")),
        },
    )
    triangles = detect_triangles(universe=[top], fee_bps=10)
    assert len(triangles) == 1
    tri = triangles[0]
    assert tri.venue == "binance"
    assert set(tri.legs) == {"USDT/BTC", "BTC/ETH", "ETH/USDT"}
    assert tri.edge_bps > 100
    assert tri.edge_bps == pytest.approx(940, abs=5)


def test_unprofitable_cycle_filtered():
    """Same pair set but with prices that produce a loss after fees."""
    # Tighten the cycle so ratio is just below 1.
    # ask_USDT_BTC = 50000, bid_BTC_ETH = 14, bid_ETH_USDT = 3050.
    # gain = 14 * 3050 / 50000 = 42700/50000 = 0.854 -> -15% gross.
    # Plus 30 bps fee -> way negative. Filtered.
    top = TopOfBook(
        venue="binance",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "BTC/ETH":  (Decimal("13.99"), Decimal("14.01")),
            "ETH/USDT": (Decimal("3000.05"), Decimal("3051")),
        },
    )
    triangles = detect_triangles(universe=[top], fee_bps=10)
    assert triangles == ()


def test_cycle_requires_same_venue():
    """Cross-venue cycles are not emit-able today (out of scope Fase 9+)."""
    binance = TopOfBook(
        venue="binance",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "BTC/ETH":  (Decimal("17.99"), Decimal("18.01")),
        },
    )
    okx = TopOfBook(
        venue="okx",
        book={"ETH/USDT": (Decimal("3050"), Decimal("3051"))},
    )
    triangles = detect_triangles(universe=[binance, okx], fee_bps=10)
    assert triangles == ()


def test_missing_orderbook_for_one_leg_skips_cycle():
    binance = TopOfBook(
        venue="binance",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "BTC/ETH":  (Decimal("17.99"),  Decimal("18.01")),
            # ETH/USDT intentionally missing.
        },
    )
    triangles = detect_triangles(universe=[binance], fee_bps=10)
    assert triangles == ()


def test_triangle_edge_bps_helper_isolated():
    """Numeric formula verification with concrete inputs.

    legs = (USDT/BTC, BTC/ETH, ETH/USDT) - orientation 1 (input order).
    gain = bid_BTC_ETH * bid_ETH_USDT / ask_USDT_BTC
         = 17.99 * 3050 / 50000
         = 54870.5 / 50000
         = 1.09741 -> +970.41 bps gross -> -30 fee = +940.41 bps net.
    """
    bids_asks = {
        "USDT/BTC": (Decimal("49999"), Decimal("50000")),
        "BTC/ETH":  (Decimal("17.99"), Decimal("18.01")),
        "ETH/USDT": (Decimal("3050"),   Decimal("3051")),
    }
    edge = triangular_edge_bps(
        ("USDT/BTC", "BTC/ETH", "ETH/USDT"), bids_asks, fee_bps=10,
    )
    assert edge > 100
    assert edge == pytest.approx(940, abs=5)


def test_triangle_edge_bps_returns_zero_when_no_loop():
    """If pairs don't share assets to close a cycle, helper returns 0."""
    bids_asks = {
        "BTC/USDT": (Decimal("49999"), Decimal("50000")),
        "BTC/ETH":  (Decimal("17.99"), Decimal("18.01")),
        # ETH/USDT missing -> cannot close loop.
    }
    edge = triangular_edge_bps(
        ("BTC/USDT", "BTC/ETH", "ETH/USDT"),
        bids_asks,
        fee_bps=10,
    )
    assert edge == 0.0


def test_default_fee_is_a_safe_constant():
    assert isinstance(TRIANGULAR_FEE_BPS_DEFAULT, int)
    assert 0 <= TRIANGULAR_FEE_BPS_DEFAULT <= 100


def test_high_fee_filters_all_cycles():
    """An absurdly high fee should drop even otherwise-profitable cycles."""
    top = TopOfBook(
        venue="binance",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "BTC/ETH":  (Decimal("17.99"),  Decimal("18.01")),
            "ETH/USDT": (Decimal("3050"),   Decimal("3051")),
        },
    )
    assert detect_triangles(universe=[top], fee_bps=10000) == ()


def test_triangle_object_carries_legs_venue_edge():
    top = TopOfBook(
        venue="kraken",
        book={
            "USDT/BTC": (Decimal("49999"), Decimal("50000")),
            "BTC/ETH":  (Decimal("17.99"),  Decimal("18.01")),
            "ETH/USDT": (Decimal("3050"),   Decimal("3051")),
        },
    )
    triangles = detect_triangles(universe=[top], fee_bps=10)
    tri = triangles[0]
    assert tri.venue == "kraken"
    assert len(tri.legs) == 3
    assert tri.edge_bps > 0
    assert isinstance(tri, Triangle)
