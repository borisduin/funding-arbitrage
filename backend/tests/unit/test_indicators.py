"""Tests for the technical indicators (ATR/EMA/MomentumAnalyzer/VolatilityFilter)."""

from __future__ import annotations

import pytest

from app.services.indicators import ATR


def _constant_tr_series(tr_value: float, n: int) -> tuple[list[float], list[float], list[float]]:
    """Build a candle series where every True Range equals ``tr_value``.

    Each candle is centred on the same midpoint, so the gap-from-prev-close
    component is bounded by ``tr_value / 2`` and never dominates the candle
    range. With this construction every True Range equals ``tr_value`` and
    Wilder's smoothing returns the same constant.
    """
    midpoint = 100.0
    half = tr_value / 2.0
    highs = [midpoint + half] * n
    lows = [midpoint - half] * n
    closes = [midpoint] * n
    return highs, lows, closes


def test_atr_returns_zero_below_minimum_length() -> None:
    atr = ATR(period=14)
    highs, lows, closes = _constant_tr_series(1.0, 10)  # one candle short of period+1
    assert atr.calculate(highs, lows, closes) == 0.0


def test_atr_constant_true_range_yields_constant_atr() -> None:
    atr = ATR(period=14)
    highs, lows, closes = _constant_tr_series(1.0, 200)
    assert atr.calculate(highs, lows, closes) == pytest.approx(1.0)


def test_atr_uses_wilder_smoothing_on_16_candles() -> None:
    # 16 candles, all TR=2.0. Wilder seed = SMA of first 14 = 2.0, then
    # every recursive step (2.0 * 13 + 2.0) / 14 = 2.0. Final ATR = 2.0.
    atr = ATR(period=14)
    highs, lows, closes = _constant_tr_series(2.0, 16)
    assert atr.calculate(highs, lows, closes) == pytest.approx(2.0, rel=1e-9)



def test_ema_returns_zero_below_period() -> None:
    from app.services.indicators import EMA

    ema = EMA(period=14)
    assert ema.calculate([1.0, 2.0, 3.0]) == 0.0  # only 3 of 14


def test_ema_seeds_with_sma_then_smooths() -> None:
    from app.services.indicators import EMA

    ema = EMA(period=3)
    # seed = mean(1,2,3) = 2.0; multiplier = 2/(3+1) = 0.5
    # next: 2 + (4-2)*0.5 = 3
    # next: 3 + (5-3)*0.5 = 4
    val = ema.calculate([1.0, 2.0, 3.0, 4.0, 5.0])
    assert val == pytest.approx(4.0)


def test_ema_update_is_incremental_and_reset_clears_state() -> None:
    from app.services.indicators import EMA

    ema = EMA(period=3)
    # Seed via batch, then update incrementally with new prices.
    ema.calculate([1.0, 2.0, 3.0])  # seeds at 2.0
    after_first = ema.update(4.0)  # 2 + (4-2)*0.5 = 3
    after_second = ema.update(5.0)  # 3 + (5-3)*0.5 = 4
    assert after_first == pytest.approx(3.0)
    assert after_second == pytest.approx(4.0)
    ema.reset()
    # After reset, the next batch must re-seed from SMA, not from prior state.
    assert ema.calculate([10.0, 20.0, 30.0]) == pytest.approx(20.0)



def _candle(high: float, low: float, close: float) -> dict:
    return {"high": high, "low": low, "close": close}


def test_momentum_returns_false_for_empty_or_short_series() -> None:
    from app.services.indicators import MomentumAnalyzer

    has, direction = MomentumAnalyzer.detect_strong_momentum([], atr=10.0)
    assert has is False
    assert direction == "none"
    has, direction = MomentumAnalyzer.detect_strong_momentum([_candle(1, 0, 0.5)], atr=10.0)
    assert has is False
    assert direction == "none"


def test_momentum_range_condition_when_latest_range_exceeds_atr() -> None:
    from app.services.indicators import MomentumAnalyzer

    # ATR=1.0, range_multiplier=1.5 → threshold = 1.5. Latest range 2.0 → has_momentum.
    candles = [_candle(1, 0, 0.5), _candle(3, 1, 2.0)]
    has, direction = MomentumAnalyzer.detect_strong_momentum(
        candles, atr=1.0, range_multiplier=1.5, consecutive_threshold=10
    )
    assert has is True
    assert direction == "none"  # only 2 closes, can't form consecutive series


def test_momentum_consecutive_up_closes() -> None:
    from app.services.indicators import MomentumAnalyzer

    # 5 strictly increasing closes → all_up, but range condition is 0 (high==low).
    candles = [_candle(1, 1, c) for c in (10, 11, 12, 13, 14)]
    has, direction = MomentumAnalyzer.detect_strong_momentum(
        candles, atr=10.0, range_multiplier=1.5, consecutive_threshold=5
    )
    assert has is True
    assert direction == "up"


def test_momentum_consecutive_down_closes() -> None:
    from app.services.indicators import MomentumAnalyzer

    candles = [_candle(1, 1, c) for c in (14, 13, 12, 11, 10)]
    has, direction = MomentumAnalyzer.detect_strong_momentum(
        candles, atr=10.0, range_multiplier=1.5, consecutive_threshold=5
    )
    assert has is True
    assert direction == "down"


def test_momentum_neither_condition_holds() -> None:
    from app.services.indicators import MomentumAnalyzer

    # Mixed closes (no consecutive series) and small range (0.5 < 1.5 * 1.0).
    candles = [
        _candle(1, 0.5, 0.8),
        _candle(1, 0.5, 0.9),
        _candle(1, 0.5, 0.7),
        _candle(1, 0.5, 0.85),
        _candle(1, 0.5, 0.75),
    ]
    has, direction = MomentumAnalyzer.detect_strong_momentum(
        candles, atr=1.0, range_multiplier=1.5, consecutive_threshold=5
    )
    assert has is False
    assert direction == "none"



def test_volatility_calm_when_atr_below_median_and_no_volume_spikes() -> None:
    from app.services.indicators import VolatilityFilter

    vf = VolatilityFilter(lookback_minutes=10)
    recent = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
    assert vf.is_volatility_calm(
        current_atr=1.0, median_atr=2.0, recent_volumes=recent, avg_volume=1.0
    ) is True


def test_volatility_not_calm_when_atr_equals_or_exceeds_median() -> None:
    from app.services.indicators import VolatilityFilter

    vf = VolatilityFilter(lookback_minutes=10)
    recent = [1.0] * 10
    assert vf.is_volatility_calm(
        current_atr=2.0, median_atr=2.0, recent_volumes=recent, avg_volume=1.0
    ) is False
    assert vf.is_volatility_calm(
        current_atr=3.0, median_atr=2.0, recent_volumes=recent, avg_volume=1.0
    ) is False


def test_volatility_not_calm_with_3x_volume_spike() -> None:
    from app.services.indicators import VolatilityFilter

    vf = VolatilityFilter(lookback_minutes=10)
    recent = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 4.0]  # 4x in last slot
    assert vf.is_volatility_calm(
        current_atr=1.0, median_atr=2.0, recent_volumes=recent, avg_volume=1.0
    ) is False


def test_volatility_calm_with_unknown_median_and_no_recent_volumes() -> None:
    from app.services.indicators import VolatilityFilter

    vf = VolatilityFilter(lookback_minutes=10)
    # median_atr=0 means we have no history; that should NOT count as breach.
    assert vf.is_volatility_calm(
        current_atr=5.0, median_atr=0.0, recent_volumes=[], avg_volume=0.0
    ) is True


def test_volatility_check_abnormal_activity_detects_3x_spike() -> None:
    from app.services.indicators import VolatilityFilter

    vf = VolatilityFilter(lookback_minutes=10)
    assert vf.check_abnormal_activity(current_volume=3.1, avg_volume=1.0) is True
    assert vf.check_abnormal_activity(current_volume=2.9, avg_volume=1.0) is False
    # Zero or missing avg_volume must not raise and must be treated as "unknown".
    assert vf.check_abnormal_activity(current_volume=10.0, avg_volume=0.0) is False
