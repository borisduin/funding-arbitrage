"""Tests for the position monitor (Fase 8.6.B).

The monitor evaluates each OPEN position on a tick and decides whether
to close it. The decision is based on three rules:

    1. **Spread normalised**: the live cross-venue basis has shrunk to a
       fraction of the entry spread (no more arb to capture).
    2. **Stop loss**: unrealized + funding-collected PnL <= -0.8 * ATR(15m) * qty.
    3. **Take profit**: funding-collected >= 0.4 * ATR(15m) * qty.
    4. **Max hold**: position has been open > 7 days (safety net).

Each rule emits a `CloseReason` tag and the monitor delegates the actual
close + Trade materialization to the Reconciler.

The monitor is pure with respect to DB / ccxt: it takes a
``MonitorContext`` whose providers supply mark prices and current
funding rates for each leg. Tests pass mock providers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.services.position_monitor import (
    CloseReason,
    MonitorConfig,
    MonitorContext,
    PositionState,
    evaluate_position,
)


def _position(
    *,
    position_id: str = "pos-1",
    asset: str = "BTC",
    quantity: Decimal = Decimal("1.0"),
    entry_spread_pct: float = 40.0,
    opened_at: datetime | None = None,
    funding_collected: Decimal = Decimal("0"),
    entry_price_long: Decimal = Decimal("65000"),
    entry_price_short: Decimal = Decimal("65000"),
) -> PositionState:
    """A canonical open position snapshot."""
    return PositionState(
        id=position_id,
        asset=asset,
        long_venue="binanceusdm",
        short_venue="bybit",
        long_symbol="BTC/USDT:USDT",
        short_symbol="BTC/USDT:USDT",
        quantity=quantity,
        entry_price_long=entry_price_long,
        entry_price_short=entry_price_short,
        entry_spread_pct=entry_spread_pct,
        funding_collected=funding_collected,
        opened_at=opened_at or datetime.now(UTC),
    )


def _ctx(
    *,
    current_long: float = 65000.0,
    current_short: float = 65000.0,
    current_funding_long: float = 0.0001,
    current_funding_short: float = 0.0001,
    atr_15m: float = 100.0,
    max_hold_hours: float = 168.0,
    spread_normalised_ratio: float = 0.5,
) -> MonitorContext:
    """Build a MonitorContext with sane defaults.

    Marks default to the same value on both venues (basis=0). Callers
    who want to test the "hold" path should either pass ``entry_spread_pct=0``
    on the position (so spread_normalised never fires) or set divergent
    marks so basis > threshold.
    """
    return MonitorContext(
        get_marks=lambda v, s: {
            ("binanceusdm", "BTC/USDT:USDT"): current_long,
            ("bybit", "BTC/USDT:USDT"): current_short,
        }[(v, s)],
        get_funding_rates=lambda v, s: {
            ("binanceusdm", "BTC/USDT:USDT"): current_funding_long,
            ("bybit", "BTC/USDT:USDT"): current_funding_short,
        }[(v, s)],
        get_atr_15m=lambda asset: atr_15m,
        config=MonitorConfig(
            max_hold_hours=max_hold_hours,
            spread_normalised_ratio=spread_normalised_ratio,
        ),
    )


# ---------------------------------------------------------------------------
# Happy paths (no close)
# ---------------------------------------------------------------------------

def test_holds_position_when_no_exit_trigger_fires() -> None:
    """Position with calm conditions → no close decision.

    With ``entry_spread_pct=0`` the spread-normalised trigger never fires
    even when marks are identical (basis=0 vs threshold=0, strict < holds).
    """
    pos = _position(entry_spread_pct=0.0)
    ctx = _ctx()
    decision = evaluate_position(pos, ctx)
    assert decision.close is False
    assert decision.reason is None
    # funding_collected_this_tick is computed from current funding rates.
    assert isinstance(decision.funding_collected_this_tick, Decimal)


def test_holds_position_with_small_basis_drift() -> None:
    """Basis moves within tolerance → no close.

    entry_spread_pct=30 (fraction 0.30). Threshold = 0.5 × 0.30 = 0.15 (15%).
    Live basis of 0.36 (36%) is well above threshold, so the position holds.
    """
    pos = _position(entry_spread_pct=30.0)
    # Basis = (75000 - 55000) / 55000 ≈ 0.3636 → 36.4%, above 15% threshold.
    ctx = _ctx(current_long=75000.0, current_short=55000.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is False


# ---------------------------------------------------------------------------
# Spread normalisation
# ---------------------------------------------------------------------------

def test_closes_when_spread_collapses_below_threshold() -> None:
    """If live basis < entry_spread × ratio → close with normalised reason."""
    pos = _position(entry_spread_pct=40.0)
    # Live basis = 0.5% / 40% = 0.0125 of entry spread → ratio 0.5 → triggers.
    ctx = _ctx(current_long=65100.0, current_short=64950.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is True
    assert decision.reason == CloseReason.SPREAD_NORMALISED


def test_does_not_close_when_basis_still_meaningful() -> None:
    """If live basis > entry_spread × ratio → hold."""
    pos = _position(entry_spread_pct=40.0)
    # Live basis = 15%; ratio threshold = 0.5 × 40 = 20% → 15% < 20% → SHOULD trigger.
    # Let me reverse: live basis = 25%; ratio threshold = 20% → 25% > 20% → hold.
    ctx = _ctx(current_long=65500.0, current_short=64875.0)
    # 65500 - 64875 = 625; 625 / 64875 = 0.00963 → 0.96% << 20% → SHOULD trigger.
    # For "does not close" we need basis > 20%. Push the prices further apart.
    ctx = _ctx(current_long=68000.0, current_short=60000.0)
    # basis = 8000 / 60000 = 13.3% > 20% threshold? No, < 20%. Need larger.
    # Use 70000/55000 → 21.4% > 20% threshold.
    ctx = _ctx(current_long=70000.0, current_short=55000.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is False


# ---------------------------------------------------------------------------
# Take profit
# ---------------------------------------------------------------------------

def test_closes_with_take_profit_when_funding_exceeds_threshold() -> None:
    """funding_collected >= 0.4 × ATR(15m) × qty → TP close."""
    # atr=100, qty=1, threshold = 0.4 × 100 × 1 = 40 USD.
    pos = _position(funding_collected=Decimal("40"))
    ctx = _ctx(atr_15m=100.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is True
    assert decision.reason == CloseReason.TAKE_PROFIT


def test_holds_when_funding_below_take_profit() -> None:
    pos = _position(funding_collected=Decimal("10"), entry_spread_pct=0.0)
    ctx = _ctx(atr_15m=100.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is False


# ---------------------------------------------------------------------------
# Stop loss
# ---------------------------------------------------------------------------

def test_closes_with_stop_loss_when_pnl_below_threshold() -> None:
    """funding_collected <= -0.8 × ATR(15m) × qty → SL close.

    Note: for funding-arb the PnL is the funding collected. A negative
    funding_collected means the spread went against us (we paid on the
    short leg, received less on the long leg).
    """
    # atr=100, qty=1, threshold = -0.8 × 100 × 1 = -80 USD.
    pos = _position(funding_collected=Decimal("-80"))
    ctx = _ctx(atr_15m=100.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is True
    assert decision.reason == CloseReason.STOP_LOSS


def test_holds_when_funding_above_stop_loss() -> None:
    pos = _position(funding_collected=Decimal("-50"), entry_spread_pct=0.0)
    ctx = _ctx(atr_15m=100.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is False


# ---------------------------------------------------------------------------
# Max hold safety net
# ---------------------------------------------------------------------------

def test_closes_with_max_hold_after_safety_window() -> None:
    """Position open longer than max_hold_hours → close."""
    opened = datetime.now(UTC) - timedelta(hours=200)
    pos = _position(opened_at=opened, entry_spread_pct=0.0)
    ctx = _ctx(max_hold_hours=168.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is True
    assert decision.reason == CloseReason.MAX_HOLD


def test_holds_within_max_hold_window() -> None:
    opened = datetime.now(UTC) - timedelta(hours=100)
    pos = _position(opened_at=opened, entry_spread_pct=0.0)
    ctx = _ctx(max_hold_hours=168.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is False


# ---------------------------------------------------------------------------
# Priority / first-wins semantics
# ---------------------------------------------------------------------------

def test_first_trigger_wins_over_secondary_rules() -> None:
    """When multiple rules fire, the highest-priority reason is returned.

    Priority order: STOP_LOSS > TAKE_PROFIT > SPREAD_NORMALISED > MAX_HOLD.
    This matches the design intent: defensive exits beat opportunistic ones.
    """
    opened = datetime.now(UTC) - timedelta(hours=200)  # also max-hold
    pos = _position(
        opened_at=opened,
        funding_collected=Decimal("-80"),  # also SL
        entry_spread_pct=0.0,
    )
    ctx = _ctx(atr_15m=100.0)
    decision = evaluate_position(pos, ctx)
    assert decision.close is True
    assert decision.reason == CloseReason.STOP_LOSS


# ---------------------------------------------------------------------------
# Hold-duration accounting
# ---------------------------------------------------------------------------

def test_decision_carries_funding_accrued_since_open() -> None:
    """Funding collected during this monitoring tick is added to the snapshot."""
    pos = _position(funding_collected=Decimal("0"), entry_spread_pct=0.0)
    # Funding rates: short leg pays us 0.05% per 8h interval.
    # For one tick representing 1h: (0.05 / 8) × notional = 0.00625 × 65000 = 406.25 USD.
    ctx = _ctx(
        current_funding_long=0.0,
        current_funding_short=0.05,  # positive funding = shorts receive
    )
    # The accrual model uses a 1h tick assumption by default.
    decision = evaluate_position(pos, ctx, tick_hours=1.0)
    assert decision.funding_collected_this_tick > Decimal("0")


def test_hold_duration_is_computed_from_opened_at() -> None:
    opened = datetime.now(UTC) - timedelta(hours=48)
    pos = _position(opened_at=opened, entry_spread_pct=0.0)
    ctx = _ctx()
    decision = evaluate_position(pos, ctx)
    assert 47.5 <= decision.hold_duration_hours <= 48.5
