"""Position reconciler.

Closes an open :class:`Position`, materializes a :class:`Trade`, and forwards
the realised PnL to the :class:`RiskManager` so its daily and consecutive-loss
counters stay in sync with reality. Idempotent: closing an already-closed
position is a no-op (returns ``success=False``) and never duplicates a Trade.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC
from decimal import Decimal

import structlog
from sqlalchemy import select

from app.models import (
    Position,
    PositionStatus,
    Trade,
    db,
)
from app.risk.risk_manager import RiskManager
from app.services.risk_state_repository import RiskStateRepository

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class CloseResult:
    """Outcome of a position close attempt."""

    success: bool
    trade_id: str | None = None
    error: str | None = None


class Reconciler:
    """Single-responsibility helper. Holds a reference to the RiskManager."""

    def __init__(
        self,
        risk_manager: RiskManager,
        state_repo: RiskStateRepository | None = None,
    ) -> None:
        self._risk = risk_manager
        self._state_repo = state_repo

    async def close_position(
        self,
        *,
        position_id: str,
        funding_collected: Decimal,
        realized_pnl: Decimal,
        fees_paid: Decimal | None = None,
        hold_duration_hours: Decimal,
        close_reason: str,
    ) -> CloseResult:
        async with db.session_factory() as session:
            try:
                pos = (await session.execute(
                    select(Position).where(Position.id == position_id)
                )).scalar_one_or_none()
                if pos is None:
                    return CloseResult(success=False, error=f"position {position_id!r} not found")
                if pos.status == PositionStatus.CLOSED:
                    return CloseResult(success=False, error=f"position {position_id!r} already closed")

                pos.status = PositionStatus.CLOSED
                # Quantize to NUMERIC(38,18) so persisted bytes roundtrip cleanly
                # (a float-from-Decimal "8.4" can read back as 8.4000...355).
                scale = Decimal("0.000000000000000001")
                pos.funding_collected = funding_collected.quantize(scale)
                pos.realized_pnl = realized_pnl.quantize(scale)
                from datetime import datetime
                pos.closed_at = datetime.now(UTC)

                # Fees source-of-truth: ``Order.fee_paid`` (per leg) is
                # written by ``live_executor._finalise_filled`` from the
                # exchange fill payload. The ``fees_paid`` parameter is a
                # fallback for callers that do not have Order rows yet
                # (paper path in the test suite, manual backfills). When
                # Order rows exist, the sum of their ``fee_paid`` wins.
                actual_fees = Decimal("0")
                if pos.long_order_id and pos.short_order_id:
                    from app.models import Order
                    order_rows = (await session.execute(
                        select(Order).where(Order.id.in_([
                            pos.long_order_id, pos.short_order_id,
                        ]))
                    )).scalars().all()
                    if order_rows:
                        actual_fees = sum(
                            (o.fee_paid or Decimal("0") for o in order_rows),
                            Decimal("0"),
                        )
                if actual_fees > 0:
                    trade_fees = actual_fees.quantize(scale)
                elif fees_paid is not None:
                    trade_fees = fees_paid.quantize(scale)
                else:
                    trade_fees = Decimal("0")
                    log.warning(
                        "reconciler.fees_missing",
                        position_id=position_id,
                        hint="neither Order.fee_paid nor fees_paid param populated",
                    )

                trade = Trade(
                    position_id=pos.id,
                    asset=pos.asset,
                    long_venue=pos.long_venue,
                    short_venue=pos.short_venue,
                    quantity=pos.quantity,
                    entry_spread_pct=Decimal("0"),
                    exit_spread_pct=Decimal("0"),
                    funding_collected=funding_collected.quantize(Decimal("0.000000000000000001")),
                    realized_pnl=realized_pnl.quantize(Decimal("0.000000000000000001")),
                    fees_paid=trade_fees,
                    hold_duration_hours=hold_duration_hours,
                    is_paper=True,
                    close_reason=close_reason,
                )
                session.add(trade)
                await session.commit()
                await session.refresh(trade)
            except Exception as exc:
                await session.rollback()
                log.warning("reconciler.close_failed", error=str(exc), position_id=position_id)
                return CloseResult(success=False, error=str(exc))

        # Risk update happens AFTER commit so a partial failure doesn't
        # desync the in-memory risk state from the persisted position.
        equity = self._risk.equity.current_equity
        pnl_pct = (realized_pnl / equity * Decimal("100")) if equity > 0 else Decimal("0")
        self._risk.record_trade_close(pnl_pct=pnl_pct, is_loss=realized_pnl < 0)

        # Persist the updated counters so a backend restart resumes where
        # we left off. Best-effort: a failed persist must not roll back the
        # trade that already committed.
        if self._state_repo is not None:
            try:
                state = await self._state_repo.load()
                if state is not None:
                    from dataclasses import replace as _replace
                    await self._state_repo.update(_replace(
                        state,
                        current_equity=self._risk.equity.current_equity,
                        peak_equity=self._risk.equity.peak_equity,
                        pnl_pct_today=self._risk.daily.pnl_pct_today,
                        consecutive_losses=self._risk.daily.consecutive_losses,
                        trades_today=self._risk.daily.trades_today,
                    ))
            except Exception as exc:  # pragma: no cover -- defensive
                log.warning("reconciler.risk_state.persist_failed", error=str(exc))

        log.info(
            "reconciler.closed",
            position_id=position_id,
            trade_id=trade.id,
            realized_pnl=str(realized_pnl),
            funding_collected=str(funding_collected),
        )
        # Fire-and-forget alert (Telegram or webhook). The stub logs and
        # exits cleanly when no ALERTS_WEBHOOK_URL is configured.
        from app.services.alerts import trade_closed
        # Normalize: SQLite drops tzinfo on read; treat naive as UTC so
        # the subtraction below is always valid.
        opened_at = pos.opened_at
        if opened_at is not None and opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=UTC)
        hold_hours = (datetime.now(UTC) - opened_at).total_seconds() / 3600.0 if opened_at else 0.0
        await trade_closed(
            position_id=position_id,
            asset=pos.asset,
            reason=close_reason,
            realized_pnl=str(realized_pnl),
            funding_collected=str(funding_collected),
            hold_duration_hours=f"{hold_hours:.2f}",
        )
        return CloseResult(success=True, trade_id=trade.id)


__all__ = ["CloseResult", "Reconciler"]
