"""
Unit tests for RiskManager.

Run:
    cd backend && pytest tests/unit/test_risk_manager.py -v

These tests verify the rules from BrokeBot are ported correctly:
- Daily loss limit halts at -2%.
- Drawdown halts at -15%.
- Consecutive losses halt at 2.
- Trades per day cap at 4.
- Position sizing = risk 1% of equity / stop distance.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from app.risk.risk_manager import (
    DailyRiskState,
    EquityState,
    RiskManager,
)


@pytest.fixture
def fresh_rm() -> RiskManager:
    equity = EquityState(current_equity=Decimal("1000"), peak_equity=Decimal("1000"))
    return RiskManager(equity=equity, daily=DailyRiskState(date=datetime.utcnow().date()))


def test_approves_normal_opportunity(fresh_rm: RiskManager) -> None:
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="BTC",
        atr_15m=Decimal("50"),
        entry_price=Decimal("65000"),
    )
    assert verdict.approved
    assert "passed" in verdict.reason.lower()
    assert verdict.suggested_size_usd is not None
    # 1% of 1000 = $10 risk; stop at 0.8*50 = $40 -> size = 10/40 = 0.25 asset units.
    assert verdict.suggested_size_usd == Decimal("0.25")


def test_rejects_when_drawdown_exceeded(fresh_rm: RiskManager) -> None:
    fresh_rm.equity.drawdown_pct = Decimal("16")  # > 15% default
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="BTC",
        atr_15m=Decimal("50"),
        entry_price=Decimal("65000"),
    )
    assert not verdict.approved
    assert "drawdown" in verdict.reason.lower()


def test_rejects_when_daily_loss_exceeded(fresh_rm: RiskManager) -> None:
    fresh_rm.daily.pnl_pct_today = Decimal("-3")  # < -2%
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="BTC",
        atr_15m=Decimal("50"),
        entry_price=Decimal("65000"),
    )
    assert not verdict.approved
    assert "daily loss" in verdict.reason.lower()


def test_rejects_when_consecutive_losses(fresh_rm: RiskManager) -> None:
    fresh_rm.daily.consecutive_losses = 2  # == MAX_CONSECUTIVE_LOSSES (2)
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="BTC",
        atr_15m=Decimal("50"),
        entry_price=Decimal("65000"),
    )
    assert not verdict.approved
    assert "consecutive" in verdict.reason.lower()


def test_rejects_when_trades_today_exceeded(fresh_rm: RiskManager) -> None:
    fresh_rm.daily.trades_today = 4  # == MAX_TRADES_PER_DAY (4)
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="BTC",
        atr_15m=Decimal("50"),
        entry_price=Decimal("65000"),
    )
    assert not verdict.approved
    assert "trades today" in verdict.reason.lower()


def test_rejects_low_net_apr(fresh_rm: RiskManager) -> None:
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("2"),  # < 5% scanner min
        opportunity_asset="BTC",
        atr_15m=Decimal("50"),
        entry_price=Decimal("65000"),
    )
    assert not verdict.approved
    assert "net apr" in verdict.reason.lower()


def test_succeeds_with_no_atr(fresh_rm: RiskManager) -> None:
    """When ATR/entry price are unknown, approve but skip sizing."""
    verdict = fresh_rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="BTC",
        atr_15m=None,
        entry_price=None,
    )
    assert verdict.approved
    assert verdict.suggested_size_usd is None


def test_position_sizing_formula() -> None:
    """1% of equity / stop distance = size in asset units."""
    equity = EquityState(current_equity=Decimal("10000"), peak_equity=Decimal("10000"))
    rm = RiskManager(equity=equity, daily=DailyRiskState(date=datetime.utcnow().date()))

    verdict = rm.evaluate_entry(
        opportunity_net_apr_pct=Decimal("25"),
        opportunity_asset="ETH",
        atr_15m=Decimal("10"),       # $10 ATR
        entry_price=Decimal("3000"),
    )
    # 1% of 10000 = $100 risk; stop = 0.8 * 10 = $8; size = 100/8 = 12.5 ETH.
    assert verdict.suggested_size_usd == Decimal("12.5")
    assert verdict.suggested_stop_price == Decimal("3000") - Decimal("8")
    assert verdict.suggested_take_profit_price == Decimal("3000") + Decimal("4")


def test_consecutive_loss_resets_on_win(fresh_rm: RiskManager) -> None:
    fresh_rm.daily.consecutive_losses = 3
    fresh_rm.record_trade_close(pnl_pct=Decimal("1"), is_loss=False)
    assert fresh_rm.daily.consecutive_losses == 0


def test_drawdown_updates_on_new_peak(fresh_rm: RiskManager) -> None:
    fresh_rm.equity.current_equity = Decimal("1000")
    fresh_rm.equity.peak_equity = Decimal("1000")
    fresh_rm.update_equity(Decimal("1100"))
    assert fresh_rm.equity.peak_equity == Decimal("1100")
    assert fresh_rm.equity.drawdown_pct == Decimal("0")


def test_drawdown_clamps_negative_on_loss(fresh_rm: RiskManager) -> None:
    fresh_rm.equity.current_equity = Decimal("1000")
    fresh_rm.equity.peak_equity = Decimal("1000")
    fresh_rm.update_equity(Decimal("800"))
    # 1000 - 800 = 200 drawdown / 1000 = 20%
    assert fresh_rm.equity.drawdown_pct == Decimal("20")
