"""Entry signal generator (BrokeBot port).

Given a snapshot of the most recent market data, the :class:`SignalGenerator`
returns either a side (``"LONG"`` or ``"SHORT"``) to enter, or ``None`` with
a list of reasons explaining the rejection. The five filters checked in
order are:

1. funding is extreme (|funding| >= threshold)
2. time-to-funding is inside the configured window
3. spread is narrow enough (spread <= spread_max)
4. volatility is calm (ATR below its median and no 3x volume spikes)
5. the trend filter (EMA + momentum alignment) does not block the side

Each filter emits exactly one tag in the returned ``reasons`` list, in the
order they were checked, so logs and tests can inspect the decision chain.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .indicators import MomentumAnalyzer, VolatilityFilter


@dataclass(frozen=True)
class MarketData:
    """Lightweight, immutable snapshot of the inputs the signal needs.

    All numeric fields default to 0.0 so tests can omit irrelevant ones.
    """

    funding_rate: float = 0.0
    spread: float = 0.0
    atr_15m: float = 0.0
    median_atr: float = 0.0
    recent_volumes: list[float] = field(default_factory=list)
    avg_volume: float = 0.0
    ema20_15m: float = 0.0
    ema50_15m: float = 0.0
    mark_price: float = 0.0
    candles_15m: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class SignalConfig:
    """Immutable tuning knobs for the signal generator.

    Defaults mirror the BrokeBot values so a zero-config build behaves the
    same as the upstream reference. Tests can construct narrower variants
    to exercise one rule at a time.
    """

    funding_threshold: float = 0.0008
    funding_window_min_minutes: int = 10
    funding_window_max_minutes: int = 90
    spread_max: float = 0.0005
    momentum_range_mult: float = 1.5
    momentum_consecutive_closes: int = 5


class SignalGenerator:
    """Compose the five entry filters into a single decision."""

    def __init__(self, config: SignalConfig) -> None:
        self.config = config
        self._momentum = MomentumAnalyzer()
        self._volatility = VolatilityFilter(lookback_minutes=10)

    def generate_signal(
        self, data: MarketData, mins_to_funding: float
    ) -> tuple[str | None, list[str]]:
        reasons: list[str] = []

        if abs(data.funding_rate) < self.config.funding_threshold:
            reasons.append("funding_not_extreme")
            return None, reasons
        reasons.append("funding_extreme")

        in_window = (
            self.config.funding_window_min_minutes
            <= mins_to_funding
            <= self.config.funding_window_max_minutes
        )
        if not in_window:
            reasons.append("outside_funding_window")
            return None, reasons
        reasons.append("funding_window_ok")

        if data.spread > self.config.spread_max:
            reasons.append("spread_too_wide")
            return None, reasons
        reasons.append("spread_ok")

        if not self._volatility.is_volatility_calm(
            current_atr=data.atr_15m,
            median_atr=data.median_atr,
            recent_volumes=list(data.recent_volumes),
            avg_volume=data.avg_volume,
        ):
            reasons.append("volatility_not_calm")
            return None, reasons
        reasons.append("vol_calm")

        side = "SHORT" if data.funding_rate > 0 else "LONG"
        if self._trend_filter_blocks(data, side):
            reasons.append("trend_filter_blocked")
            return None, reasons
        reasons.append("trend_filter_passed")

        return side, reasons

    def _trend_filter_blocks(self, data: MarketData, side: str) -> bool:
        """Return True iff a strong momentum candle series and aligned EMAs
        both point against the desired side.

        Rules (BrokeBot spec):
        - SHORT blocked when price > EMA20 AND EMA20 > EMA50 AND momentum is "up"
        - LONG  blocked when price < EMA20 AND EMA20 < EMA50 AND momentum is "down"
        Otherwise we pass (insufficient candles, no strong momentum, or
        momentum direction does not oppose the requested side).
        """
        if not data.candles_15m or len(data.candles_15m) < 5:
            return False
        if data.ema20_15m == 0.0 or data.ema50_15m == 0.0:
            return False
        has_momentum, momentum_direction = self._momentum.detect_strong_momentum(
            data.candles_15m,
            data.atr_15m,
            range_multiplier=self.config.momentum_range_mult,
            consecutive_threshold=self.config.momentum_consecutive_closes,
        )
        if not has_momentum:
            return False
        if side == "SHORT":
            return (
                data.mark_price > data.ema20_15m
                and data.ema20_15m > data.ema50_15m
                and momentum_direction == "up"
            )
        if side == "LONG":
            return (
                data.mark_price < data.ema20_15m
                and data.ema20_15m < data.ema50_15m
                and momentum_direction == "down"
            )
        return False


__all__ = ["MarketData", "SignalConfig", "SignalGenerator"]
