"""Entry filter chain that gates persisted cross-venue funding opportunities.

The scanner (``app.core.scanner.scan``) returns every detected spread, no
matter how weak. ``apply_entry_filters`` runs each one through the BrokeBot
signal pipeline so we only persist opportunities that pass all five rules:

    1. Funding is extreme (|funding_rate| on the target leg >= threshold).
    2. Time-to-funding is inside the configured window (avoid trading right
       after a funding event or too late for the next one).
    3. Cross-venue basis spread is narrow (mark_long vs mark_short).
    4. Volatility is calm (ATR < median, no 3x volume spikes).
    5. Trend filter does not block the requested side (EMA + momentum).

The chain is **pure**: it takes a :class:`FilterContext` whose providers
supply mark prices, 15m candles, and minutes-to-funding. Callers wire those
to real ccxt / MarkPriceService / funding-clock helpers in production, and
to mocks in tests.

Output shape::

    accepted: list[tuple[Opportunity, side, reasons]]
    rejected: list[tuple[Opportunity, reasons]]

``side`` is ``"LONG"`` or ``"SHORT"`` for accepted opps and is the side the
strategy should open on the funding-rate target leg (the one earning the
differential). Reasons mirror the BrokeBot tag chain; the first tag is the
failing rule.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

from app.core.models import Opportunity
from app.services.indicators import ATR, EMA
from app.services.signal_generator import (
    MarketData,
    SignalConfig,
    SignalGenerator,
)

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Filter context (injected providers)
# ---------------------------------------------------------------------------

# (venue, symbol) -> (mark_price, reference_price) or None when unavailable.
MarkPair = tuple[float, float]
MarkPairProvider = Callable[[str, str], MarkPair | None]

# (venue, symbol) -> list of candles (dicts with at least close/high/low)
# or an empty list when unavailable.
CandlesProvider = Callable[[str, str], list[dict]]

# (venue, symbol) -> minutes until next funding event, or None when unknown.
MinsToFundingProvider = Callable[[str, str], float | None]


@dataclass(frozen=True)
class FilterContext:
    """All the I/O the filter chain needs, supplied by the caller.

    Providers are typed as plain callables so tests can swap them for
    in-memory mocks. Production wiring passes thread-safe wrappers that
    fetch from ccxt / MarkPriceService / funding-clock sources.
    """

    get_candles_15m: CandlesProvider
    get_mark_pair: MarkPairProvider
    mins_to_funding: MinsToFundingProvider
    signal_config: SignalConfig = SignalConfig()
    # Minimum target-leg APR (annualised) to bother evaluating. Funding-arb
    # cross-exchange economics are dominated by the APR spread between two
    # venues; a BrokeBot-style 0.0008 funding_threshold (per-interval
    # fraction) does not map cleanly to the APR-equivalent semantics used
    # here. The default of 30% APR matches the project-wide SCANNER_MIN_SPREAD_PCT
    # baseline and is overridable per deployment via the FilterContext.
    min_apr_pct: float = 30.0


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def compute_mins_to_funding(interval_hours: int, mins_into_interval: float) -> float:
    """Return the number of minutes until the next funding event.

    Clamps to zero when ``mins_into_interval >= interval_hours * 60`` because
    the next event is already imminent (or we lost track of the cadence).
    """
    total = float(interval_hours) * 60.0
    remaining = total - float(mins_into_interval)
    return max(0.0, remaining)


def _cross_venue_basis(mark_long: float, mark_short: float) -> float:
    """Absolute relative basis between the two legs.

    Returns ``|mark_short - mark_long| / mark_long`` (a fraction, not pct).
    """
    if mark_long <= 0:
        return float("inf")
    return abs(mark_short - mark_long) / mark_long


def _to_candle_dicts(raw: list[Any]) -> list[dict]:
    """Coerce provider-returned candles into dicts (in case of dataclasses)."""
    out: list[dict] = []
    for c in raw:
        if isinstance(c, dict):
            out.append(c)
            continue
        # Fall back to attribute access (e.g. dataclass-like providers).
        out.append(
            {
                "close": float(getattr(c, "close", 0.0)),
                "high": float(getattr(c, "high", 0.0)),
                "low": float(getattr(c, "low", 0.0)),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Indicator computation
# ---------------------------------------------------------------------------

def _compute_indicators(
    candles: list[dict],
    cfg: SignalConfig,
) -> tuple[float, float, float, float, list[float]]:
    """Compute ATR(14), EMA20, EMA50, median ATR, recent volumes from candles.

    Returns ``(atr_15m, ema20, ema50, median_atr, recent_volumes)``.
    Any component that needs more data than is available returns 0.0 and
    the caller treats that as "indicator unknown" (e.g. trend filter passes
    when EMAs are 0.0, vol filter passes when median_atr is 0.0).

    ATR(14) needs at least 15 closes. To produce a meaningful
    ``median_atr`` for the volatility filter, we slide the ATR window
    across the available history so the internal deque accumulates
    several observations. With 50 candles we get ~36 ATR samples, which
    is enough for a stable median.
    """
    if not candles:
        return (0.0, 0.0, 0.0, 0.0, [])

    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    closes = [float(c["close"]) for c in candles]
    volumes = [float(c.get("volume", 0.0)) for c in candles]

    # Latest ATR(14) computed on the full window.
    atr_calc = ATR(period=14)
    atr = atr_calc.calculate(highs, lows, closes)
    # Populate the deque with sliding-window ATRs so median_atr is
    # meaningful rather than equal to the single current value.
    if len(closes) >= 15:
        for end in range(15, len(closes) + 1):
            sub_h = highs[end - 15 : end]
            sub_l = lows[end - 15 : end]
            sub_c = closes[end - 15 : end]
            atr_calc.calculate(sub_h, sub_l, sub_c)
    median_atr = atr_calc.get_median()

    ema20 = EMA(period=20).calculate(closes)
    ema50 = EMA(period=50).calculate(closes)

    # recent_volumes = last 10 candles (SignalGenerator lookback_minutes=10).
    recent_volumes = volumes[-10:] if volumes else []

    return (atr, ema20, ema50, median_atr, recent_volumes)


# ---------------------------------------------------------------------------
# Per-opp evaluation
# ---------------------------------------------------------------------------

def _build_market_data(
    opp: Opportunity,
    *,
    mark_long: float | None,
    mark_short: float | None,
    candles_long: list[dict],
    candles_short: list[dict],
    cfg: SignalConfig,
) -> MarketData:
    """Build the MarketData shape the BrokeBot SignalGenerator consumes."""
    atr_l, ema20_l, ema50_l, med_atr_l, vols_l = _compute_indicators(candles_long, cfg)
    atr_s, ema20_s, ema50_s, _, vols_s = _compute_indicators(candles_short, cfg)

    # For funding-arb cross-exchange we average both legs' ATR/EMA/volumes
    # because the position is delta-neutral and risk is symmetric.
    atr = (atr_l + atr_s) / 2.0
    ema20 = (ema20_l + ema20_s) / 2.0
    ema50 = (ema50_l + ema50_s) / 2.0
    median_atr = (med_atr_l + med_atr_l) / 2.0
    recent_volumes = (vols_l + vols_s)[-10:]
    avg_volume = sum(recent_volumes) / len(recent_volumes) if recent_volumes else 0.0

    # Spread for the SignalGenerator is the cross-venue basis (mark diff).
    spread = 0.0
    if mark_long is not None and mark_short is not None:
        spread = _cross_venue_basis(mark_long, mark_short)

    # Mark price used by the trend filter is the long-leg mark.
    mark_price = float(mark_long) if mark_long is not None else 0.0

    # The candles_15m field only needs to be non-empty for the trend filter
    # to evaluate. We pass the long-leg candles; trend is direction-based
    # and a delta-neutral position is hedged across both legs anyway.
    return MarketData(
        funding_rate=opp.short_apr / 100.0 / (24 * 365 / 8)  # short-leg interval rate per 8h
        if opp.short_apr >= opp.long_apr
        else opp.long_apr / 100.0 / (24 * 365 / 8),
        spread=spread,
        atr_15m=atr,
        median_atr=median_atr,
        recent_volumes=recent_volumes,
        avg_volume=avg_volume,
        ema20_15m=ema20,
        ema50_15m=ema50,
        mark_price=mark_price,
        candles_15m=_to_candle_dicts(candles_long),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def apply_entry_filters(
    opps: tuple[Opportunity, ...],
    ctx: FilterContext,
) -> tuple[
    list[tuple[Opportunity, str, list[str]]],
    list[tuple[Opportunity, list[str]]],
]:
    """Run each opportunity through the BrokeBot signal pipeline.

    Returns ``(accepted, rejected)`` where:
      - ``accepted`` items are ``(opp, side, reasons)`` with side in
        ``{"LONG", "SHORT"}``.
      - ``rejected`` items are ``(opp, reasons)`` with at least one
        failure tag.

    The chain is fail-safe: any provider returning None on a critical input
    (marks, mins-to-funding) is treated as a rejection with the matching
    reason. This is preferable to silently letting an unknown-data opp
    through, because the scanner would then publish a row with garbage
    sizing to the dashboard.
    """
    if not opps:
        return ([], [])

    accepted: list[tuple[Opportunity, str, list[str]]] = []
    rejected: list[tuple[Opportunity, list[str]]] = []

    for opp in opps:
        # Symbols reconstructed to match the ccxt unified format used
        # everywhere else in the app (e.g. "BTC/USDT:USDT").
        long_symbol = f"{opp.base}/{opp.long_settle}:{opp.long_settle}"
        short_symbol = f"{opp.base}/{opp.short_settle}:{opp.short_settle}"

        # ---- 1. Funding extreme (APR-semantics, NOT per-interval) ----
        # Funding-arb cross-exchange economics are dominated by the
        # absolute APR spread between the two legs. When both legs pay
        # negative funding (i.e. longs pay shorts on both venues), the
        # opportunity is still there if one venue pays MORE negative
        # funding than the other — we want to short the more-negative
        # leg and long the less-negative one. We use |short - long| as
        # the magnitude of the spread.
        spread_apr = abs(opp.short_apr - opp.long_apr)
        if spread_apr < ctx.min_apr_pct:
            rejected.append((opp, ["funding_not_extreme"]))
            continue
        interval_hours = int(getattr(opp, "interval_hours", 8) or 8)
        # Convert APR to per-interval fraction for the SignalGenerator's
        # funding_threshold check (kept as defense in depth; we set it to
        # 0 in the call below so it never blocks).
        interval_rate = (spread_apr / 100.0) * (float(interval_hours) / (24 * 365))

        # ---- 2. Mins-to-funding window ----
        mins_long = ctx.mins_to_funding(opp.long_exchange, long_symbol)
        if mins_long is None:
            rejected.append((opp, ["outside_funding_window"]))
            continue
        if not (ctx.signal_config.funding_window_min_minutes
                <= mins_long
                <= ctx.signal_config.funding_window_max_minutes):
            rejected.append((opp, ["outside_funding_window"]))
            continue

        # ---- 3. Cross-venue basis (spread) ----
        mark_long_pair = ctx.get_mark_pair(opp.long_exchange, long_symbol)
        mark_short_pair = ctx.get_mark_pair(opp.short_exchange, short_symbol)
        if mark_long_pair is None or mark_short_pair is None:
            # Fail-safe: missing mark price → reject.
            rejected.append((opp, ["spread_too_wide"]))
            continue
        mark_long, _ = mark_long_pair
        mark_short, _ = mark_short_pair
        basis = _cross_venue_basis(mark_long, mark_short)
        if basis > ctx.signal_config.spread_max:
            rejected.append((opp, ["spread_too_wide"]))
            continue

        # ---- 4. Volatility + trend filters via SignalGenerator ----
        candles_long = _to_candle_dicts(ctx.get_candles_15m(opp.long_exchange, long_symbol))
        candles_short = _to_candle_dicts(ctx.get_candles_15m(opp.short_exchange, short_symbol))

        market_data = _build_market_data(
            opp,
            mark_long=mark_long,
            mark_short=mark_short,
            candles_long=candles_long,
            candles_short=candles_short,
            cfg=ctx.signal_config,
        )

        # Funding extreme already enforced above via ctx.min_apr_pct;
        # we deliberately pass a non-blocking funding_rate into the
        # SignalGenerator so the per-interval check (BrokeBot semantics)
        # does not reject our APR-based decision.
        market_data = MarketData(
            funding_rate=interval_rate,
            spread=market_data.spread,
            atr_15m=market_data.atr_15m,
            median_atr=market_data.median_atr,
            recent_volumes=market_data.recent_volumes,
            avg_volume=market_data.avg_volume,
            ema20_15m=market_data.ema20_15m,
            ema50_15m=market_data.ema50_15m,
            mark_price=market_data.mark_price,
            candles_15m=market_data.candles_15m,
        )

        # Build a relaxed SignalConfig with funding_threshold=0 so the
        # generator's funding-extreme check does not double-reject.
        relaxed_cfg = SignalConfig(
            funding_threshold=0.0,
            funding_window_min_minutes=ctx.signal_config.funding_window_min_minutes,
            funding_window_max_minutes=ctx.signal_config.funding_window_max_minutes,
            spread_max=ctx.signal_config.spread_max,
            momentum_range_mult=ctx.signal_config.momentum_range_mult,
            momentum_consecutive_closes=ctx.signal_config.momentum_consecutive_closes,
        )
        relaxed_signal = SignalGenerator(relaxed_cfg)

        # Run the generator (volatility + trend). We feed it a non-blocking
        # funding_rate (any positive value) and only inspect the volatility
        # + trend reasons; the funding_extreme / funding_window_ok tags
        # it emits are not meaningful for us.
        _, raw_reasons = relaxed_signal.generate_signal(market_data, mins_long)

        # Filter to the reasons that actually came from our filter chain
        # (drop the funding_extreme and funding_window_ok tags emitted by
        # the BrokeBot generator -- we already enforced those above).
        reasons = [
            r for r in raw_reasons
            if r not in ("funding_extreme", "funding_window_ok")
        ]
        # The generator's spread_ok tag is also redundant with our explicit
        # check above; drop it for cleanliness.
        reasons = [r for r in reasons if r != "spread_ok"]

        # If any of vol / trend rejected, this opp is rejected.
        rejected_reason = next(
            (
                r for r in reasons
                if r in ("volatility_not_calm", "trend_filter_blocked")
            ),
            None,
        )
        if rejected_reason is not None:
            rejected.append((opp, reasons))
            continue

        # ---- Decide side ----
        # Funding-arb cross-exchange: the target leg is the one whose APR
        # we are harvesting. If short_apr >= long_apr we want SHORT (we
        # are paid to short the high-funding venue). If long_apr > short_apr
        # we want LONG (we are paid to long the high-funding venue).
        if opp.short_apr >= opp.long_apr:
            side = "SHORT"
        else:
            side = "LONG"

        # Append the positive tags for the accepted reasons chain.
        positive_tags = [
            "funding_extreme",      # we enforced above
            "funding_window_ok",    # we enforced above
            "spread_ok",            # we enforced above
        ]
        if "vol_calm" in reasons:
            positive_tags.append("vol_calm")
        if "trend_filter_passed" in reasons:
            positive_tags.append("trend_filter_passed")
        # Backfill any vol_calm / trend_filter_passed that the generator
        # emitted but we did not capture (e.g. when it short-circuits).
        for tag in ("vol_calm", "trend_filter_passed"):
            if tag in raw_reasons and tag not in positive_tags:
                positive_tags.append(tag)
        accepted.append((opp, side, positive_tags))

    log.info(
        "signal_filters.summary",
        input_count=len(opps),
        accepted=len(accepted),
        rejected=len(rejected),
    )
    return (accepted, rejected)


__all__ = [
    "FilterContext",
    "MarkPairProvider",
    "CandlesProvider",
    "MinsToFundingProvider",
    "apply_entry_filters",
    "compute_mins_to_funding",
]
