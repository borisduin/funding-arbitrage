"""Unit tests for app.services.live_providers helpers.

Covers the pure-Python ATR(15m) computation. The live provider
bundle is exercised end-to-end in Fase 8.9 subphase 12; these
unit tests focus on the math so we get a fast, deterministic
signal on correctness without network or DB.
"""

from __future__ import annotations

from app.services.live_providers import _compute_atr_15m


def _make_candles(prices: list[float]) -> list[dict]:
    """Build a candle list from a flat price series (close=high=low=open)."""
    return [
        {
            "timestamp": 1_700_000_000 + i * 900,  # 15-min spacing
            "open": p,
            "high": p,
            "low": p,
            "close": p,
            "volume": 0.0,
        }
        for i, p in enumerate(prices)
    ]


def test_compute_atr_15m_returns_none_when_too_few_candles() -> None:
    """Need period + 1 candles minimum (the first is the prev_close anchor)."""
    assert _compute_atr_15m(_make_candles([100.0] * 14)) is None  # exactly period -> None
    assert _compute_atr_15m(_make_candles([100.0] * 15)) is not None


def test_compute_atr_15m_is_zero_when_prices_constant() -> None:
    """Constant series -> TR is always 0 -> ATR is 0 (returns None per spec)."""
    atr = _compute_atr_15m(_make_candles([100.0] * 30))
    assert atr is None  # spec: returns None when atr <= 0


def test_compute_atr_15m_constant_step_matches_tr() -> None:
    """If price steps by 1 every candle, TR is 1, ATR converges to 1."""
    prices = [100.0 + i for i in range(30)]  # 100, 101, 102, ...
    atr = _compute_atr_15m(prices=_make_candles(prices))
    # After the initial 14-period mean, ATR settles at exactly 1.0
    # because each TR is 1.0 (close diff between consecutive candles).
    assert atr is not None
    assert abs(atr - 1.0) < 1e-9


def test_compute_atr_15m_uses_high_low_range() -> None:
    """A candle with high-low=5 should produce TR=5 even if close is unchanged."""
    candles = [
        {"timestamp": 1, "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 0.0},
    ] * 15
    # Now insert a single spike: open=100, high=110, low=95, close=100.
    # TR = max(110-95, |110-100|, |95-100|) = max(15, 10, 5) = 15.
    candles.append({"timestamp": 2, "open": 100.0, "high": 110.0, "low": 95.0, "close": 100.0, "volume": 0.0})
    atr = _compute_atr_15m(candles=candles)
    # Most of the 14 true ranges are 0 (constant), the last is 15.
    # Seed ATR = mean(TR[0..14]) = 15/14. Smoothed once with TR[14]=15
    # gives ATR = 15/14. The rest of the candles (constant) smooth
    # it back toward 0 but slowly. We just assert the result is
    # positive and bounded by the spike.
    assert atr is not None
    assert 0 < atr < 15
