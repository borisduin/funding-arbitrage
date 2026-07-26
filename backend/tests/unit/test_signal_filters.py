"""Tests for the entry-filter chain that gates persisted opportunities (Fase 8.6.A).

The filter chain lives in ``app.services.signal_filters`` and composes the
five BrokeBot rules already implemented in ``SignalGenerator``:

    1. funding-rate extreme
    2. mins-to-funding inside the configured window
    3. cross-venue basis spread (mark_long vs mark_short) inside spread_max
    4. volatility calm (ATR < median, no 3x volume spikes)
    5. trend filter (EMA + momentum alignment)

The point of ``apply_entry_filters`` is to evaluate each raw ``CoreOpportunity``
returned by the scanner and emit (a) the side we should take and (b) the reason
chain that led there. The scanner then persists only the accepted ones.

The filter chain is pure: it takes a ``FilterContext`` whose providers supply
mark prices, 15m candles, and time-to-funding. Providers are callables so we
can mock them in tests without touching ccxt.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.core.models import Opportunity
from app.services.signal_filters import (
    FilterContext,
    apply_entry_filters,
    compute_mins_to_funding,
)
from app.services.signal_generator import SignalConfig

# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------

@dataclass
class _Candle:
    """Minimal candle shape consumed by SignalGenerator."""
    close: float
    high: float | None = None
    low: float | None = None

    def as_dict(self) -> dict:
        return {
            "close": self.close,
            "high": self.high if self.high is not None else self.close,
            "low": self.low if self.low is not None else self.close,
        }


def _opportunity(
    *,
    base: str = "BTC",
    long_exchange: str = "binanceusdm",
    short_exchange: str = "bybit",
    long_apr: float = 5.0,
    short_apr: float = 45.0,
    interval_hours: int = 8,
) -> Opportunity:
    """A canonical cross-venue opp with sane defaults."""
    return Opportunity(
        base=base,
        long_exchange=long_exchange,
        short_exchange=short_exchange,
        long_apr=long_apr,
        short_apr=short_apr,
        long_settle="USDT",
        short_settle="USDT",
        gross_apr=short_apr - long_apr,
        min_quote_volume=5_000_000.0,
        round_trip_cost_pct=0.1,
        net_apr=short_apr - long_apr - 0.1,
        break_even_days=10.0,
        interval_hours=interval_hours,
    )


def _calm_candles(n: int = 50, start: float = 100.0) -> list[dict]:
    """Calm-but-realistic candles that pass the volatility filter.

    The BrokeBot volatility filter rejects when ``current_atr >= median_atr``,
    so the helper must produce a series whose **median ATR > current ATR**.
    Real markets have that shape: the median reflects a busier history and
    the current window is calmer.

    Construction: each candle's range decays exponentially from a noisy
    start (range ~ 1.0) to a quiet tail (range ~ 0.05). The close drifts
    gently upward so trend does not get a free pass either.
    """
    out: list[dict] = []
    close = start
    import math
    for i in range(n):
        # Range decays from ~1.0 at i=0 to ~0.05 at i=n-1.
        decay = math.exp(-i / 12.0)
        rng = max(0.05, 1.0 * decay)
        close += 0.05  # tiny drift
        out.append({
            "close": close,
            "high": close + rng,
            "low": close - rng,
            "volume": 1.0 + rng,
        })
    return out


def _make_ctx(
    *,
    mark_long: float = 100.0,
    mark_short: float = 100.05,
    candles_long: list[dict] | None = None,
    candles_short: list[dict] | None = None,
    mins_to_funding: float = 30.0,
    spread_max: float = 0.0005,
) -> FilterContext:
    """Build a FilterContext with default providers that return sane values."""
    candles_long = candles_long if candles_long is not None else _calm_candles()
    candles_short = candles_short if candles_short is not None else _calm_candles(start=99.95)

    def _candles(venue: str, symbol: str) -> list[dict]:
        return candles_long if venue == "binanceusdm" else candles_short

    def _mark(venue: str, symbol: str) -> tuple[float, float] | None:
        # Returns (mark, reference_price). Both are the same for our purposes.
        if venue == "binanceusdm":
            return (mark_long, mark_long)
        return (mark_short, mark_short)

    def _mins(venue: str, symbol: str) -> float | None:
        return mins_to_funding

    return FilterContext(
        get_candles_15m=_candles,
        get_mark_pair=_mark,
        mins_to_funding=_mins,
        signal_config=SignalConfig(spread_max=spread_max),
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

def test_accepts_opp_with_calm_market_and_passable_filters() -> None:
    """Opp with positive funding_rate on the short leg + calm market -> SHORT."""
    opp = _opportunity(short_apr=45.0, long_apr=5.0)
    accepted, rejected = apply_entry_filters((opp,), _make_ctx())
    assert len(accepted) == 1
    assert len(rejected) == 0
    accepted_opp, side, reasons = accepted[0]
    assert accepted_opp.base == "BTC"
    # Funding on the SHORT leg is +45% APR → in funding-arb the SHORT side
    # receives funding from the longs. We always short the high-APR leg.
    assert side == "SHORT"
    assert "funding_extreme" in reasons
    assert "trend_filter_passed" in reasons


def test_accepts_opp_with_long_leg_as_income_source() -> None:
    """Opp where long_apr > short_apr → we LONG the high-funding leg.

    In funding-arb cross-exchange we always pick the side whose APR is the
    income source. If the long leg pays more (long_apr > short_apr) we go
    LONG on the long venue; otherwise SHORT on the short venue.
    """
    # long_apr=35, short_apr=5 → spread_apr=30 (== default min_apr_pct).
    opp = _opportunity(long_apr=35.0, short_apr=5.0)
    accepted, _ = apply_entry_filters((opp,), _make_ctx())
    assert len(accepted) == 1
    _, side, _ = accepted[0]
    assert side == "LONG"


# ---------------------------------------------------------------------------
# Rejection reasons
# ---------------------------------------------------------------------------

def test_rejects_when_funding_not_extreme() -> None:
    """Tiny gross_apr → spread below threshold → reject."""
    opp = _opportunity(long_apr=10.0, short_apr=10.05)  # spread_apr = 0.05 < 30
    accepted, rejected = apply_entry_filters((opp,), _make_ctx())
    assert len(accepted) == 0
    assert len(rejected) == 1
    _, reasons = rejected[0]
    assert "funding_not_extreme" in reasons


def test_accepts_opp_with_both_legs_negative_funding() -> None:
    """Both legs pay negative funding but the spread is still large.

    Real case: bybit -100% APR and binanceusdm -50% APR. The spread is
    50% APR — a real opportunity. We short the more-negative leg (bybit)
    and long the less-negative one (binanceusdm).
    """
    opp = _opportunity(long_apr=-50.0, short_apr=-100.0)  # spread_apr = 50
    accepted, rejected = apply_entry_filters((opp,), _make_ctx())
    assert len(accepted) == 1
    _, side, _ = accepted[0]
    # short_apr (-100) < long_apr (-50) → we want LONG on the long leg.
    assert side == "LONG"


def test_rejects_outside_funding_window() -> None:
    """mins_to_funding > max_window → reject."""
    opp = _opportunity()
    ctx = _make_ctx(mins_to_funding=200.0)  # > 90 min default window
    accepted, rejected = apply_entry_filters((opp,), ctx)
    assert len(accepted) == 0
    assert any("outside_funding_window" in reasons for _, reasons in rejected)


def test_rejects_when_cross_venue_basis_too_wide() -> None:
    """Mark prices diverge by > spread_max → reject."""
    opp = _opportunity()
    # 1% basis → far above spread_max=0.0005
    ctx = _make_ctx(mark_long=100.0, mark_short=101.0)
    accepted, rejected = apply_entry_filters((opp,), ctx)
    assert len(accepted) == 0
    assert any("spread_too_wide" in reasons for _, reasons in rejected)


def test_rejects_when_volatility_not_calm() -> None:
    """High ATR relative to median → reject."""
    # Build a history of calm candles, then make the most recent one wild.
    calm = _calm_candles(50, start=100.0)
    wild = _Candle(close=100.0, high=200.0, low=50.0).as_dict()
    candles_long = calm + [wild]
    opp = _opportunity()
    ctx = _make_ctx(candles_long=candles_long)
    accepted, rejected = apply_entry_filters((opp,), ctx)
    assert len(accepted) == 0
    assert any("volatility_not_calm" in reasons for _, reasons in rejected)


def test_rejects_when_market_strongly_up_against_short_intent() -> None:
    """Strong up-momentum AND positive funding (wants SHORT) → reject.

    Realistically, this manifests either as ``trend_filter_blocked`` (if
    the volatility filter happens to pass) or ``volatility_not_calm``
    (if the strong up-move produces a high ATR relative to the median).
    We accept either reason because both correctly block entry into a
    position that would be fighting the trend.
    """
    candles = [_Candle(close=100.0 + i * 1.0).as_dict() for i in range(60)]
    opp = _opportunity()
    ctx = _make_ctx(candles_long=candles, candles_short=candles)
    accepted, rejected = apply_entry_filters((opp,), ctx)
    assert len(accepted) == 0
    assert any(
        r in ("trend_filter_blocked", "volatility_not_calm")
        for _, reasons in rejected
        for r in reasons
    )


# ---------------------------------------------------------------------------
# Mixed batches
# ---------------------------------------------------------------------------

def test_processes_mixed_batch_and_partitions_accepted_vs_rejected() -> None:
    """Three opps: one passes, one fails funding, one fails basis."""
    ok_opp = _opportunity(base="BTC")
    funding_fail = _opportunity(base="ETH", long_apr=10.0, short_apr=10.05)
    basis_fail = _opportunity(base="SOL")

    def _mins(venue: str, symbol: str) -> float:
        return 30.0

    def _mark(venue: str, symbol: str):
        # SOL pair has wide basis on the SHORT leg only (bybit). The mark
        # price for the SOL short leg is 102; the long leg (binanceusdm)
        # is at 100. Cross-venue basis = (102 - 100) / 100 = 0.02.
        if venue == "bybit" and "SOL" in symbol:
            return (102.0, 102.0)  # mark=102, ref=102
        return (100.0, 100.05)

    def _candles(venue: str, symbol: str) -> list[dict]:
        return _calm_candles()

    ctx = FilterContext(
        get_candles_15m=_candles,
        get_mark_pair=_mark,
        mins_to_funding=_mins,
        signal_config=SignalConfig(),
    )
    accepted, rejected = apply_entry_filters((ok_opp, funding_fail, basis_fail), ctx)
    assert len(accepted) == 1
    assert accepted[0][0].base == "BTC"
    assert {r[0].base for r in rejected} == {"ETH", "SOL"}


def test_returns_empty_lists_for_empty_input() -> None:
    accepted, rejected = apply_entry_filters((), _make_ctx())
    assert accepted == []
    assert rejected == []


# ---------------------------------------------------------------------------
# Resilience to provider failures
# ---------------------------------------------------------------------------

def test_treats_missing_candles_as_trend_filter_pass() -> None:
    """When candles are empty, trend filter passes (cannot judge)."""
    opp = _opportunity()

    def _empty_candles(venue: str, symbol: str) -> list[dict]:
        return []

    ctx = FilterContext(
        get_candles_15m=_empty_candles,
        get_mark_pair=lambda v, s: (100.0, 100.0),
        mins_to_funding=lambda v, s: 30.0,
        signal_config=SignalConfig(),
    )
    accepted, _ = apply_entry_filters((opp,), ctx)
    # Funding extreme + window OK + spread OK + vol OK (no candles → no median) +
    # trend passes (no candles) → should be accepted.
    assert len(accepted) == 1


def test_treats_missing_marks_as_spread_fail_safe() -> None:
    """If mark price unavailable for a leg, treat as spread_too_wide (fail-safe)."""
    opp = _opportunity()

    def _no_mark(venue: str, symbol: str):
        return None

    ctx = FilterContext(
        get_candles_15m=lambda v, s: _calm_candles(),
        get_mark_pair=_no_mark,
        mins_to_funding=lambda v, s: 30.0,
        signal_config=SignalConfig(),
    )
    accepted, rejected = apply_entry_filters((opp,), ctx)
    assert len(accepted) == 0
    assert any("spread_too_wide" in reasons for _, reasons in rejected)


def test_treats_missing_mins_to_funding_as_outside_window() -> None:
    """If mins-to-funding unknown, fail-safe as outside_funding_window."""
    opp = _opportunity()

    def _no_mins(venue: str, symbol: str):
        return None

    ctx = FilterContext(
        get_candles_15m=lambda v, s: _calm_candles(),
        get_mark_pair=lambda v, s: (100.0, 100.0),
        mins_to_funding=_no_mins,
        signal_config=SignalConfig(),
    )
    accepted, rejected = apply_entry_filters((opp,), ctx)
    assert len(accepted) == 0
    assert any("outside_funding_window" in reasons for _, reasons in rejected)


# ---------------------------------------------------------------------------
# compute_mins_to_funding (pure helper)
# ---------------------------------------------------------------------------

def test_compute_mins_to_funding_basic() -> None:
    """Pure helper: returns minutes until the next funding event.

    interval_hours=8 → next funding in (8*60) - elapsed minutes.
    """
    # 2 hours elapsed in an 8-hour cycle → 360 minutes to next funding.
    result = compute_mins_to_funding(interval_hours=8, mins_into_interval=120.0)
    assert result == pytest.approx(360.0)


def test_compute_mins_to_funding_clamps_to_zero() -> None:
    """If we are past the interval, mins-to-funding is 0 (next event imminent)."""
    result = compute_mins_to_funding(interval_hours=8, mins_into_interval=500.0)
    assert result == 0.0


def test_compute_mins_to_funding_handles_one_hour_venues() -> None:
    """Hyperliquid / Kraken use 1h funding."""
    result = compute_mins_to_funding(interval_hours=1, mins_into_interval=10.0)
    assert result == pytest.approx(50.0)
