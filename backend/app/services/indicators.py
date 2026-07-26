"""Technical indicators — pure-Python, no I/O.

Each class is a small, deterministic calculator that can be unit-tested in
isolation. These are the building blocks the signal generator composes.

References:
- Wilder's smoothing for ATR (recursive average, period-1 decay)
- Standard EMA with SMA seed for the initial value
"""

from __future__ import annotations

from collections import deque


class ATR:
    """Average True Range (Wilder smoothing).

    Inputs are full OHLC series. Returns the most recent ATR value. Keeps an
    internal history of past ATR values so :meth:`get_median` can compute the
    rolling median ATR over a configurable lookback.
    """

    def __init__(self, period: int = 14) -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self.period = period
        self._values: deque[float] = deque(maxlen=1000)

    @staticmethod
    def true_range(high: float, low: float, prev_close: float) -> float:
        return max(high - low, abs(high - prev_close), abs(low - prev_close))

    def calculate(self, highs: list[float], lows: list[float], closes: list[float]) -> float:
        if len(highs) < self.period + 1 or len(lows) < self.period + 1 or len(closes) < self.period + 1:
            return 0.0
        true_ranges = [
            self.true_range(highs[i], lows[i], closes[i - 1])
            for i in range(1, len(highs))
        ]
        if len(true_ranges) < self.period:
            return 0.0
        atr = sum(true_ranges[: self.period]) / self.period
        for tr in true_ranges[self.period:]:
            atr = (atr * (self.period - 1) + tr) / self.period
        self._values.append(atr)
        return atr

    def get_median(self, lookback_periods: int | None = None) -> float:
        if not self._values:
            return 0.0
        values = list(self._values) if lookback_periods is None else list(self._values)[-lookback_periods:]
        if not values:
            return 0.0
        sorted_vals = sorted(values)
        n = len(sorted_vals)
        if n % 2 == 1:
            return float(sorted_vals[n // 2])
        return (sorted_vals[n // 2 - 1] + sorted_vals[n // 2]) / 2.0


class EMA:
    """Exponential Moving Average seeded with a simple moving average.

    Once enough values have been observed, each new value is folded in with
    the standard recursive formula ``ema = (price - ema) * k + ema`` where
    ``k = 2 / (period + 1)``. The instance is stateful; :meth:`reset` clears
    the seed so the next batch re-initialises from its own SMA.
    """

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self.period = period
        self.multiplier = 2.0 / (period + 1)
        self.ema: float | None = None

    def calculate(self, prices: list[float]) -> float:
        if len(prices) < self.period:
            return 0.0
        if self.ema is None:
            self.ema = sum(prices[: self.period]) / self.period
            start_idx = self.period
        else:
            start_idx = 0
        for price in prices[start_idx:]:
            self.ema = (price - self.ema) * self.multiplier + self.ema
        return self.ema

    def update(self, price: float) -> float:
        if self.ema is None:
            self.ema = price
        else:
            self.ema = (price - self.ema) * self.multiplier + self.ema
        return self.ema

    def reset(self) -> None:
        self.ema = None


class MomentumAnalyzer:
    """Detect strong momentum conditions from a recent candle window.

    Momentum is "strong" if either:
    - the latest candle's range exceeds ``range_multiplier * atr``, or
    - the last ``consecutive_threshold`` closes are strictly monotonic.

    Returns ``(has_momentum, direction)`` where ``direction`` is ``"up"``,
    ``"down"`` or ``"none"``. Range-only triggers report ``"none"`` because
    a single wide candle does not by itself indicate direction.
    """

    @staticmethod
    def detect_strong_momentum(
        candles: list[dict],
        atr: float,
        range_multiplier: float = 1.5,
        consecutive_threshold: int = 5,
    ) -> tuple[bool, str]:
        if not candles or len(candles) < 2:
            return False, "none"

        latest = candles[-1]
        candle_range = latest["high"] - latest["low"]
        range_condition = candle_range > (range_multiplier * atr)

        direction = "none"
        consecutive_condition = False
        if len(candles) >= consecutive_threshold:
            recent_closes = [c["close"] for c in candles[-consecutive_threshold:]]
            all_up = all(
                recent_closes[i] < recent_closes[i + 1]
                for i in range(len(recent_closes) - 1)
            )
            all_down = all(
                recent_closes[i] > recent_closes[i + 1]
                for i in range(len(recent_closes) - 1)
            )
            consecutive_condition = all_up or all_down
            if all_up:
                direction = "up"
            elif all_down:
                direction = "down"

        return (range_condition or consecutive_condition), direction


class VolatilityFilter:
    """Detect abnormal volatility or volume spikes for an entry gate.

    ``is_volatility_calm`` returns True when (a) we have no median ATR
    history yet, OR (b) current ATR is strictly below the median AND the
    last ``lookback_minutes`` volumes contain no 3x spikes. ``check_abnormal_activity``
    inspects a single volume against the running average and reports whether
    it is a spike (>= 3x by default).
    """

    def __init__(self, lookback_minutes: int = 10) -> None:
        if lookback_minutes < 1:
            raise ValueError("lookback_minutes must be >= 1")
        self.lookback_minutes = lookback_minutes

    def check_abnormal_activity(
        self,
        current_volume: float,
        avg_volume: float,
        spike_threshold: float = 3.0,
    ) -> bool:
        if not avg_volume or avg_volume == 0:
            return False
        return current_volume > (avg_volume * spike_threshold)

    def is_volatility_calm(
        self,
        current_atr: float,
        median_atr: float,
        recent_volumes: list[float],
        avg_volume: float,
    ) -> bool:
        if median_atr > 0 and current_atr >= median_atr:
            return False
        if recent_volumes and avg_volume > 0:
            window = recent_volumes[-self.lookback_minutes:]
            for vol in window:
                if vol > (avg_volume * 3.0):
                    return False
        return True

