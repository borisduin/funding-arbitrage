"""Tests for the entry signal generator (BrokeBot port, immutable dataclasses)."""

from __future__ import annotations

from app.services.signal_generator import (
    MarketData,
    SignalConfig,
    SignalGenerator,
)


def _candle(close: float, high: float | None = None, low: float | None = None) -> dict:
    return {
        "close": close,
        "high": high if high is not None else close,
        "low": low if low is not None else close,
    }


def _default_config() -> SignalConfig:
    return SignalConfig(
        funding_threshold=0.0008,
        funding_window_min_minutes=10,
        funding_window_max_minutes=90,
        spread_max=0.0005,
        momentum_range_mult=1.5,
        momentum_consecutive_closes=5,
    )


def _calm_data(funding_rate: float = 0.001) -> MarketData:
    """MarketData that passes every filter except those under test."""
    return MarketData(
        funding_rate=funding_rate,
        spread=0.0001,
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=99.0,
        candles_15m=[_candle(100 + i) for i in range(20)],  # monotonically up
    )


def test_signal_rejects_when_funding_below_threshold() -> None:
    side, reasons = SignalGenerator(_default_config()).generate_signal(
        _calm_data(funding_rate=0.0001), mins_to_funding=30.0
    )
    assert side is None
    assert reasons == ["funding_not_extreme"]


def test_signal_rejects_outside_funding_window() -> None:
    config = _default_config()
    data = _calm_data(funding_rate=0.005)
    # Too early (just after funding) and too late (just before next reset).
    early_side, early_reasons = SignalGenerator(config).generate_signal(data, mins_to_funding=2.0)
    late_side, late_reasons = SignalGenerator(config).generate_signal(data, mins_to_funding=120.0)
    assert early_side is None
    assert "outside_funding_window" in early_reasons
    assert late_side is None
    assert "outside_funding_window" in late_reasons


def test_signal_rejects_when_spread_too_wide() -> None:
    config = _default_config()
    data = MarketData(
        funding_rate=0.005,
        spread=0.0010,  # > spread_max (0.0005)
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=99.0,
        candles_15m=[_candle(100 + i) for i in range(20)],
    )
    side, reasons = SignalGenerator(config).generate_signal(data, mins_to_funding=30.0)
    assert side is None
    assert "spread_too_wide" in reasons


def test_signal_rejects_when_volatility_not_calm() -> None:
    config = _default_config()
    data = MarketData(
        funding_rate=0.005,
        spread=0.0001,
        atr_15m=3.0,           # >= median_atr → not calm
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=99.0,
        candles_15m=[_candle(100 + i) for i in range(20)],
    )
    side, reasons = SignalGenerator(config).generate_signal(data, mins_to_funding=30.0)
    assert side is None
    assert "volatility_not_calm" in reasons



def _candle(close: float, high: float | None = None, low: float | None = None) -> dict:
    return {
        "close": close,
        "high": high if high is not None else close,
        "low": low if low is not None else close,
    }


def test_trend_filter_passes_when_candles_missing() -> None:
    """With no candle history the trend filter must not block (it cannot judge)."""
    from app.services.signal_generator import MarketData, SignalConfig, SignalGenerator

    data = MarketData(
        funding_rate=0.005,
        spread=0.0001,
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=99.0,
        candles_15m=[],
    )
    side, reasons = SignalGenerator(SignalConfig()).generate_signal(data, 30.0)
    assert side == "SHORT"
    assert reasons[-1] == "trend_filter_passed"


def test_trend_filter_passes_when_no_strong_momentum() -> None:
    """No strong momentum → no block, even if EMAs disagree."""
    from app.services.signal_generator import MarketData, SignalConfig, SignalGenerator

    data = MarketData(
        funding_rate=0.005,
        spread=0.0001,
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=110.0,  # EMA20 > EMA50 (uptrend)
        ema50_15m=100.0,
        mark_price=105.0,
        # Mixed closes — no consecutive run, range tiny.
        candles_15m=[
            _candle(100.0), _candle(101.0), _candle(99.0), _candle(100.5),
            _candle(100.5), _candle(99.5),
        ],
    )
    side, reasons = SignalGenerator(SignalConfig()).generate_signal(data, 30.0)
    assert side == "SHORT"
    assert reasons[-1] == "trend_filter_passed"


def test_trend_filter_blocks_short_with_strong_upward_momentum() -> None:
    """SHORT blocked when price>EMA20, EMA20>EMA50, and momentum is up."""
    from app.services.signal_generator import MarketData, SignalConfig, SignalGenerator

    candles = [_candle(close=c) for c in (100, 101, 102, 103, 104, 105)]
    data = MarketData(
        funding_rate=0.005,           # positive funding → wants SHORT
        spread=0.0001,
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=99.0,
        mark_price=110.0,              # above EMA20
        candles_15m=candles,            # 5 strictly increasing closes
    )
    side, reasons = SignalGenerator(SignalConfig()).generate_signal(data, 30.0)
    assert side is None
    assert reasons[-1] == "trend_filter_blocked"


def test_trend_filter_blocks_long_with_strong_downward_momentum() -> None:
    """LONG blocked when price<EMA20, EMA20<EMA50, and momentum is down."""
    from app.services.signal_generator import MarketData, SignalConfig, SignalGenerator

    candles = [_candle(close=c) for c in (105, 104, 103, 102, 101, 100)]
    data = MarketData(
        funding_rate=-0.005,          # negative funding → wants LONG
        spread=0.0001,
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=101.0,              # EMA20 < EMA50 (downtrend)
        mark_price=95.0,              # below EMA20
        candles_15m=candles,           # 5 strictly decreasing closes
    )
    side, reasons = SignalGenerator(SignalConfig()).generate_signal(data, 30.0)
    assert side is None
    assert reasons[-1] == "trend_filter_blocked"


def test_trend_filter_passes_when_momentum_direction_mismatches_side() -> None:
    """Momentum up, but we want SHORT (negative funding) — no block."""
    from app.services.signal_generator import MarketData, SignalConfig, SignalGenerator

    candles = [_candle(close=c) for c in (100, 101, 102, 103, 104, 105)]
    data = MarketData(
        funding_rate=-0.005,          # wants LONG
        spread=0.0001,
        atr_15m=1.0,
        median_atr=2.0,
        recent_volumes=[1.0] * 10,
        avg_volume=1.0,
        ema20_15m=100.0,
        ema50_15m=99.0,
        mark_price=110.0,
        candles_15m=candles,
    )
    side, reasons = SignalGenerator(SignalConfig()).generate_signal(data, 30.0)
    assert side == "LONG"
    assert reasons[-1] == "trend_filter_passed"
