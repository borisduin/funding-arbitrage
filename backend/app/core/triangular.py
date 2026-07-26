"""Triangular arbitrage detection (Fase 8.0 - pure functions only).

What is triangular arbitrage?
Same-venue, 3-leg cycle exploiting price discrepancy between 3 trading
pairs sharing assets. Example:

  USDT -> BTC -> ETH -> USDT (USDT cycle, ends back in USDT)
  BTC -> USDC -> ETH -> BTC  (BTC cycle, ends back in BTC)

EDGE FORMULA
============
For a 3-leg cycle starting and ending in quote Q, taking the form
  pay Q at leg[0] ask (we buy base of leg[0])
  sell base of leg[0] at leg[1] bid (we receive base of leg[1])
  sell base of leg[1] at leg[2] bid (we receive Q again)

The cycle ratio in Q units per 1 Q input:
    gain = bid_leg[1] * bid_leg[2] / ask_leg[0]
    (where all bids/asks are in Q per-base terms)

If gain > 1, the cycle is profitable before fees. We pay 3 legs * fee_bps.

CYCLES GENERATION
=================
A 3-leg cycle needs 3 distinct ccxt pairs sharing assets so the
graph closes. Given N pairs on a single venue, we enumerate all
unordered triples (A, B, C) of pairs and test whether their
base/quote graph forms a closed loop. Then we evaluate each closed
loop in BOTH directions (cycle orientation).

This module is pure: no I/O, no global state, no mutation of arguments.
Same architectural contract as app.core.arbitrage.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Sequence
from decimal import Decimal
from itertools import combinations

from .models import TopOfBook, Triangle

_log = logging.getLogger(__name__)


# Default retail fee in basis points per leg.
TRIANGULAR_FEE_BPS_DEFAULT = 5


def _parse_symbol(symbol: str) -> tuple[str, str]:
    """Parse 'BASE/QUOTE' or 'BASE/QUOTE:SETTLE' into (base, quote)."""
    bare = symbol.split(":", 1)[0]
    parts = bare.split("/", 1)
    if len(parts) != 2:
        raise ValueError(f"unrecognised symbol format: {symbol!r}")
    return parts[0], parts[1]


def _ordered_edge_bps(
    legs: Sequence[tuple[str, str]],
    bids_asks: dict[tuple[str, str], tuple[Decimal, Decimal]],
    fee_bps: int,
) -> float:
    """Compute net edge for an ORDERED 3-leg cycle given parsed (base, quote)
    pairs and a parallel dict keyed by (base, quote) tuples.

    Convention: legs[0] = pay leg (we BUY at ask), legs[1] = (we SELL at bid),
    legs[2] = we SELL at bid. The cycle ratio formula is:

        gain = bid_legs[1] / ask_legs[0] * bid_legs[2]

    The product bid_leg[1]/bid_leg[2] must be in compatible units (the base
    of legs[0] cancels). Specifically:
        legs[0] = (X0, Q0)    pay Q0, receive X0.
        legs[1] = (X1, Q1)    sell X1, but we have X0: need Q1=X0.
        legs[2] = (X2, Q2)    sell X2, we have X1: need Q2=X1.
        Also need Q0=Q2 (cycle closes).

    So the topology must be: X0 sold for X1, X1 sold for X2, X0 paid for
    cycle closure, with X0 -> X2 -> X1 -> X0 ... we said:
      legs[0] quote = legs[1] base (Q0=X0, no actually Q0=X1' for some X1').
      I keep mixing myself up. We require the 3 pairs to form
      a closed loop, and we test BOTH orientations.
    """
    ask_0 = bids_asks[legs[0]][1]
    bid_1 = bids_asks[legs[1]][0]
    bid_2 = bids_asks[legs[2]][0]
    if ask_0 <= 0:
        return 0.0
    gain = (bid_1 * bid_2) / ask_0
    gross_bps = float((gain - Decimal("1")) * Decimal("10000"))
    return gross_bps - 3 * fee_bps


def triangular_edge_bps(
    legs: Sequence[str],
    bids_asks: dict[str, tuple[Decimal, Decimal]],
    fee_bps: int = TRIANGULAR_FEE_BPS_DEFAULT,
) -> float:
    """Public helper: parse symbol strings, evaluate the cycle in both
    orientations if possible, return the BEST net edge bps.

    Orientation 1: legs[0]=pay, legs[1]=sell, legs[2]=sell.
    Orientation 2: reverse the cycle: legs in reverse order with same
    semantics applied.

    Returns the maximum (best for the trader) of the orientations
    that yield a coherent loop. If neither orientation closes a loop
    (e.g. shares don't connect), returns 0.0.

    Loop-closure check: each pair shares one asset with the next. The
    final pair must share an asset with the first.
    """
    if len(legs) != 3:
        raise ValueError(f"triangular_edge_bps requires 3 legs, got {len(legs)}")
    for leg in legs:
        if leg not in bids_asks:
            return 0.0

    parsed = [_parse_symbol(leg) for leg in legs]
    # Check loop closure: legs in cycle order (leg0 quote == leg1 base,
    # leg1 quote == leg2 base, leg2 quote == leg0 base).
    def closes(seq_legs):
        return (
            seq_legs[0][1] == seq_legs[1][0]   # leg0 quote == leg1 base
            and seq_legs[1][1] == seq_legs[2][0]
            and seq_legs[2][1] == seq_legs[0][0]
        )

    book = {parse: bids_asks[legs[i]] for i, parse in enumerate(parsed)}

    best = 0.0
    # Orientation 1
    if closes(parsed):
        edge = _ordered_edge_bps(tuple(parsed), book, fee_bps)
        best = max(best, edge)
    # Orientation 2 (reversed cycle direction)
    reversed_parsed = tuple(reversed(parsed))
    if closes(reversed_parsed):
        edge = _ordered_edge_bps(reversed_parsed, book, fee_bps)
        best = max(best, edge)
    return best


def _build_cycles(pairs: Iterable[str]) -> Iterable[tuple[str, str, str]]:
    """Yield all 3-symbol cycles that form closed base/quote loops.

    For a 3-leg cycle on the same venue, the 3 pairs' (base, quote)
    edges must form a closed graph. We enumerate all unordered triples
    of pairs and keep those whose edges are compatible.

    A triple of pairs forms a valid cycle if and only if the union of
    their base+quote asset names contains exactly 3 distinct names
    (with no node appearing as base twice or quote twice). In a closed
    cycle of 3 pairs, each asset appears exactly twice: once as a base
    (meaning we trade into it) and once as a quote (we trade out of it).

    For simplicity we enumerate all (i,j,k) triples of distinct pairs
    and accept any whose union of base+quote has exactly 3 distinct
    names. The actual orientation is resolved in triangular_edge_bps.
    """
    pairs_list = list(pairs)
    if len(pairs_list) < 3:
        return
    for i, j, k in combinations(range(len(pairs_list)), 3):
        triple = (pairs_list[i], pairs_list[j], pairs_list[k])
        assets = set()
        for sym in triple:
            base, quote = _parse_symbol(sym)
            assets.add(base)
            assets.add(quote)
        if len(assets) == 3:
            yield triple


def _suggested_size_usdt() -> Decimal:
    """Naive cycle size placeholder. Fase 8.1 (orderbook streams) will
    replace this with depth-aware sizing based on real L2 data."""
    return Decimal("10")


def detect_triangles(
    universe: Iterable[TopOfBook],
    fee_bps: int = TRIANGULAR_FEE_BPS_DEFAULT,
    min_edge_bps: float = 1.0,
) -> tuple[Triangle, ...]:
    """Find all profitable triangular cycles across the supplied venues."""
    if fee_bps < 0:
        raise ValueError(f"fee_bps must be non-negative, got {fee_bps}")
    if min_edge_bps < 0:
        raise ValueError(f"min_edge_bps must be non-negative, got {min_edge_bps}")

    by_venue: dict[str, list[Triangle]] = defaultdict(list)
    for top in universe:
        if not top.book:
            continue
        pairs = list(top.book.keys())
        for legs in _build_cycles(pairs):
            bid_ask = {sym: top.book[sym] for sym in legs}
            net_bps = triangular_edge_bps(legs, bid_ask, fee_bps=fee_bps)
            if net_bps < min_edge_bps:
                continue
            gross_bps = net_bps + 3 * fee_bps
            size = _suggested_size_usdt()
            by_venue[top.venue].append(Triangle(
                venue=top.venue,
                legs=tuple(legs),
                gross_edge_bps=gross_bps,
                edge_bps=net_bps,
                suggested_size_usdt=size,
            ))

    all_tris: list[Triangle] = []
    for tris in by_venue.values():
        all_tris.extend(tris)
    all_tris.sort(key=lambda t: t.edge_bps, reverse=True)
    return tuple(all_tris)


__all__ = [
    "TRIANGULAR_FEE_BPS_DEFAULT",
    "triangular_edge_bps",
    "detect_triangles",
]
