"""
Risk manager -- ported from BrokeBot (GareBear99/BrokeBot), adapted to
CryptoFundingArb-style dataclasses.

Why a separate module (not inside core/)?
    - Risk is the single most safety-critical concern. It MUST be auditable
      in isolation and tested exhaustively.
    - The risk gate is consulted BEFORE any order execution. It returns
      approve/reject + reason; the caller decides what to do with the verdict.

Source mappings (BrokeBot -> here):
    BrokeBot risk_manager.py        -> RiskManager (this file)
    BrokeBot signal_generator.py    -> future: app/services/signal_generator.py
    BrokeBot position_manager.py    -> future: app/services/execution.py
    BrokeBot indicators.py (ATR/EMA) -> future: app/services/indicators.py
    BrokeBot config.DRY_RUN         -> app.core.config.settings.DRY_RUN
    BrokeBot logger.py (JSONL)      -> app.utils.logger (next file)

NON-NEGOTIABLE RULES (from BrokeBot, ported verbatim where applicable):
    R1. DRY_RUN default true. Live mode requires Boris explicit confirmation.
    R2. Position sizing: risk 1% of equity per trade.
    R3. Stop loss: 0.8x ATR(15m) from entry.
    R4. Take profit: 0.4x ATR(15m).
    R5. Daily loss limit: halt at -2% daily PnL.
    R6. Consecutive loss limit: halt after 2 losses.
    R7. Drawdown limit: halt at -15% from peak.
    R8. Max 2 entries per funding interval, 4 per day.
    R9. Emergency exits on spread widening or rapid price moves.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import structlog

from app.core.config import settings
from app.metrics import RISK_EVALUATIONS_TOTAL


def _record_risk_metric(approved: bool, reason: str) -> None:
    """Map a free-form reason string to a low-cardinality label bucket
    then increment RISK_EVALUATIONS_TOTAL. Called from every branch of
    evaluate_entry() (one per return point)."""
    reason_l = reason.lower()
    if "drawdown" in reason_l:
        bucket = "drawdown"
    elif "daily loss" in reason_l:
        bucket = "daily_loss"
    elif "consecutive" in reason_l:
        bucket = "consecutive_losses"
    elif "trades today" in reason_l:
        bucket = "trades_per_day"
    elif "entries this funding" in reason_l:
        bucket = "entries_per_funding"
    elif "net apr" in reason_l or "spread" in reason_l:
        bucket = "low_apr"
    elif reason == "all risk gates passed":
        bucket = "passed"
    else:
        bucket = "other"
    RISK_EVALUATIONS_TOTAL.labels(
        approved=str(approved).lower(), reason=bucket
    ).inc()



log = structlog.get_logger(__name__)


# ============================================================
# Dataclasses (immutable value objects)
# ============================================================

@dataclass(frozen=True)
class RiskVerdict:
    """The risk gate verdict on a proposed trade."""
    approved: bool
    reason: str
    suggested_size_usd: Decimal | None = None
    suggested_stop_price: Decimal | None = None
    suggested_take_profit_price: Decimal | None = None


@dataclass
class DailyRiskState:
    """Mutable per-day risk counters. Updated by the scanner / executor as trades resolve."""
    date: date
    pnl_pct_today: Decimal = Decimal("0")
    trades_today: int = 0
    entries_this_funding_interval: int = 0
    consecutive_losses: int = 0
    last_funding_interval_at: datetime | None = None


@dataclass
class EquityState:
    """Mutable equity tracker. Updated by the executor / reconciler."""
    current_equity: Decimal
    peak_equity: Decimal
    drawdown_pct: Decimal = Decimal("0")


@dataclass
class ATRState:
    """ATR snapshot for the asset being traded."""
    symbol: str
    atr_15m: Decimal
    computed_at: datetime


# ============================================================
# Risk Manager
# ============================================================

class RiskManager:
    """
    Stateless risk gate. All state lives in injected DailyRiskState + EquityState.

    Usage:
        rm = RiskManager(equity=EquityState(current_equity=Decimal("1000"), peak_equity=Decimal("1000")))
        verdict = rm.evaluate_entry(
            opportunity_net_apr_pct=Decimal("25"),
            opportunity_asset="BTCUSDT",
            atr_15m=Decimal("50"),
            entry_price=Decimal("65000"),
        )
        if not verdict.approved:
            log.warning("risk.rejected", reason=verdict.reason)
            return
        # place orders using verdict.suggested_size_usd, etc.
    """

    def __init__(
        self,
        equity: EquityState,
        daily: DailyRiskState | None = None,
    ) -> None:
        self.equity = equity
        self.daily = daily or DailyRiskState(date=datetime.utcnow().date())

    # ---- Public API ----

    def evaluate_entry(
        self,
        opportunity_net_apr_pct: Decimal,
        opportunity_asset: str,
        atr_15m: Decimal | None,
        entry_price: Decimal | None,
    ) -> RiskVerdict:
        """
        Evaluate a proposed entry. Returns approve/reject + suggested size.

        Order of checks (fail-fast on the first reject):
            1. Drawdown.
            2. Daily loss.
            3. Consecutive losses.
            4. Trades per day.
            5. Entries per funding interval.
            6. Min net APR.
        """
        # 1. Drawdown
        if self.equity.drawdown_pct >= Decimal(str(settings.MAX_DRAWDOWN_PCT)):
            _record_risk_metric(False, f"drawdown {self.equity.drawdown_pct:.2f}% >= max {settings.MAX_DRAWDOWN_PCT}%")
            return RiskVerdict(
                approved=False,
                reason=f"drawdown {self.equity.drawdown_pct:.2f}% >= max {settings.MAX_DRAWDOWN_PCT}%",
            )

        # 2. Daily loss
        if self.daily.pnl_pct_today <= -Decimal(str(settings.MAX_DAILY_LOSS_PCT)):
            _record_risk_metric(False, f"daily loss {self.daily.pnl_pct_today:.2f}% <= -{settings.MAX_DAILY_LOSS_PCT}%")
            return RiskVerdict(
                approved=False,
                reason=f"daily loss {self.daily.pnl_pct_today:.2f}% <= -{settings.MAX_DAILY_LOSS_PCT}%",
            )

        # 3. Consecutive losses
        if self.daily.consecutive_losses >= settings.MAX_CONSECUTIVE_LOSSES:
            _record_risk_metric(False, f"consecutive losses {self.daily.consecutive_losses} >= {settings.MAX_CONSECUTIVE_LOSSES}")
            return RiskVerdict(
                approved=False,
                reason=f"consecutive losses {self.daily.consecutive_losses} >= {settings.MAX_CONSECUTIVE_LOSSES}",
            )

        # 4. Trades per day
        if self.daily.trades_today >= settings.MAX_TRADES_PER_DAY:
            _record_risk_metric(False, f"trades today {self.daily.trades_today} >= {settings.MAX_TRADES_PER_DAY}")
            return RiskVerdict(
                approved=False,
                reason=f"trades today {self.daily.trades_today} >= {settings.MAX_TRADES_PER_DAY}",
            )

        # 5. Entries per funding interval
        if self.daily.entries_this_funding_interval >= settings.MAX_ENTRIES_PER_FUNDING:
            _record_risk_metric(False, f"entries this funding interval {self.daily.entries_this_funding_interval} >= {settings.MAX_ENTRIES_PER_FUNDING}")
            return RiskVerdict(
                approved=False,
                reason=f"entries this funding interval {self.daily.entries_this_funding_interval} >= {settings.MAX_ENTRIES_PER_FUNDING}",
            )

        # 6. Min net APR
        if opportunity_net_apr_pct < Decimal(str(settings.SCANNER_MIN_SPREAD_PCT)):
            _record_risk_metric(False, f"net APR {opportunity_net_apr_pct:.2f}% < min {settings.SCANNER_MIN_SPREAD_PCT}%")
            return RiskVerdict(
                approved=False,
                reason=f"net APR {opportunity_net_apr_pct:.2f}% < min {settings.SCANNER_MIN_SPREAD_PCT}%",
            )

        # 7. Position sizing (only if ATR + entry price are known)
        if atr_15m is None or entry_price is None or atr_15m <= 0 or entry_price <= 0:
            suggested_size = None
            stop_price = None
            tp_price = None
        else:
            stop_distance = atr_15m * Decimal(str(settings.ATR_STOP_MULTIPLIER))
            tp_distance = atr_15m * Decimal(str(settings.ATR_TP_MULTIPLIER))
            risk_amount = self.equity.current_equity * Decimal(str(settings.RISK_PER_TRADE_PCT)) / Decimal("100")
            suggested_size = risk_amount / stop_distance if stop_distance > 0 else None
            stop_price = entry_price - stop_distance
            tp_price = entry_price + tp_distance

        log.info(
            "risk.approved",
            asset=opportunity_asset,
            net_apr_pct=str(opportunity_net_apr_pct),
            suggested_size_usd=str(suggested_size) if suggested_size else None,
            dry_run=settings.DRY_RUN,
        )

        _record_risk_metric(True, "all risk gates passed")
        return RiskVerdict(
            approved=True,
            reason="all risk gates passed",
            suggested_size_usd=suggested_size,
            suggested_stop_price=stop_price,
            suggested_take_profit_price=tp_price,
        )

    # ---- State mutators (called by the executor / reconciler) ----

    def record_trade_open(self) -> None:
        """Call when an order has been submitted (regardless of fill)."""
        self.daily.trades_today += 1
        self.daily.entries_this_funding_interval += 1

    def record_trade_close(self, pnl_pct: Decimal, is_loss: bool) -> None:
        """Call when a position is closed. Updates daily pnl and consecutive losses."""
        self.daily.pnl_pct_today += pnl_pct
        if is_loss:
            self.daily.consecutive_losses += 1
        else:
            self.daily.consecutive_losses = 0

    def update_equity(self, new_equity: Decimal) -> None:
        """Call after reconciling with the exchange. Updates peak + drawdown."""
        self.equity.current_equity = new_equity
        if new_equity > self.equity.peak_equity:
            self.equity.peak_equity = new_equity
        if self.equity.peak_equity > 0:
            self.equity.drawdown_pct = (
                (self.equity.peak_equity - new_equity) / self.equity.peak_equity * Decimal("100")
            )

    def reset_funding_interval(self) -> None:
        """Call when a new funding interval begins."""
        self.daily.entries_this_funding_interval = 0

    def reset_daily(self) -> None:
        """Call at UTC midnight."""
        self.daily = DailyRiskState(date=datetime.utcnow().date())

    def evaluate_triangle(
        self,
        edge_bps: Decimal,
        venue: str,
        min_edge_bps: Decimal,
    ) -> RiskVerdict:
        """Gate a triangular cycle for entry.

        Reuses the same halt buckets as the funding path (drawdown,
        daily loss, consecutive losses, trades today, entries this
        funding interval) but the size filter is "edge_bps >=
        ``min_edge_bps``" instead of "net_apr_pct >= some absolute APR
        threshold". The caller passes the desired threshold so each
        scanner can pick its own value (``settings.TRIANGULAR_MIN_EDGE_BPS``).

        Returns ``RiskVerdict.approved`` bool + reason. NO suggested size
        or stop price - triangular sizing is depth-aware (Fase 8.3+)
        and triangular stops do not map cleanly to ATR(15m).
        """
        # 1. Drawdown
        if self.equity.drawdown_pct >= Decimal(str(settings.MAX_DRAWDOWN_PCT)):
            _record_risk_metric(
                False,
                f"drawdown {self.equity.drawdown_pct:.2f}% >= max {settings.MAX_DRAWDOWN_PCT}%",
            )
            return RiskVerdict(
                approved=False,
                reason=f"drawdown {self.equity.drawdown_pct:.2f}% >= max {settings.MAX_DRAWDOWN_PCT}%",
            )

        # 2. Daily loss
        if self.daily.pnl_pct_today <= -Decimal(str(settings.MAX_DAILY_LOSS_PCT)):
            _record_risk_metric(
                False,
                f"daily loss {self.daily.pnl_pct_today:.2f}% <= -{settings.MAX_DAILY_LOSS_PCT}%",
            )
            return RiskVerdict(
                approved=False,
                reason=f"daily loss {self.daily.pnl_pct_today:.2f}% <= -{settings.MAX_DAILY_LOSS_PCT}%",
            )

        # 3. Consecutive losses
        if self.daily.consecutive_losses >= settings.MAX_CONSECUTIVE_LOSSES:
            _record_risk_metric(
                False,
                f"consecutive losses {self.daily.consecutive_losses} >= {settings.MAX_CONSECUTIVE_LOSSES}",
            )
            return RiskVerdict(
                approved=False,
                reason=f"consecutive losses {self.daily.consecutive_losses} >= {settings.MAX_CONSECUTIVE_LOSSES}",
            )

        # 4. Trades per day
        if self.daily.trades_today >= settings.MAX_TRADES_PER_DAY:
            _record_risk_metric(
                False,
                f"trades today {self.daily.trades_today} >= {settings.MAX_TRADES_PER_DAY}",
            )
            return RiskVerdict(
                approved=False,
                reason=f"trades today {self.daily.trades_today} >= {settings.MAX_TRADES_PER_DAY}",
            )

        # 5. Entries per funding interval (reused for the per-cycle cap)
        if self.daily.entries_this_funding_interval >= settings.MAX_ENTRIES_PER_FUNDING:
            _record_risk_metric(
                False,
                f"entries this funding interval {self.daily.entries_this_funding_interval} >= {settings.MAX_ENTRIES_PER_FUNDING}",
            )
            return RiskVerdict(
                approved=False,
                reason=(
                    f"entries this funding interval "
                    f"{self.daily.entries_this_funding_interval} >= "
                    f"{settings.MAX_ENTRIES_PER_FUNDING}"
                ),
            )

        # 6. Min edge (caller-supplied threshold in bps)
        if Decimal(str(edge_bps)) < min_edge_bps:
            _record_risk_metric(
                False,
                f"edge {edge_bps:.1f}bps < min {min_edge_bps}bps",
            )
            return RiskVerdict(
                approved=False,
                reason=f"edge {edge_bps:.1f}bps < min {min_edge_bps}bps",
            )

        _record_risk_metric(True, "tri_scanner_passed")
        return RiskVerdict(
            approved=True,
            reason="tri_scanner_passed",
        )


__all__ = [
    "RiskManager",
    "RiskVerdict",
    "DailyRiskState",
    "EquityState",
    "ATRState",
]
