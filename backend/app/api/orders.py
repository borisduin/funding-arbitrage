"""
POST /orders/preview + POST /orders/execute -- manual mode endpoints (Fase 4).

Preview: builds a sizing + risk verdict for a given opportunity WITHOUT touching
the database. Execute: requires the literal confirmation "CONFIRM", enforces
DRY_RUN=true, then delegates to :class:`ExecutionService` which materialises
two paper orders and a Position row.

If you want to wire this to a real exchange, the only piece to swap is
``ExecutionService.place_delta_neutral`` to call ``ccxt.create_order`` per leg
and leave the orders in PENDING until the exchange ack arrives.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import settings
from app.models import (
    Opportunity,
    OpportunityStatus,
    db,
)
from app.risk.risk_manager import DailyRiskState, EquityState, RiskManager
from app.services.execution import ExecutionService

router = APIRouter()


# ---- Schemas ---------------------------------------------------------------

class OrderPreviewRequest(BaseModel):
    asset: str = Field(..., description="e.g. BTC")
    long_venue: str = Field(..., description="ccxt id of venue where we LONG (pay funding)")
    short_venue: str = Field(..., description="ccxt id of venue where we SHORT (earn funding)")
    notional_usd: Decimal = Field(..., gt=0)
    entry_price_long: Decimal | None = Field(default=None, gt=0)
    entry_price_short: Decimal | None = Field(default=None, gt=0)
    atr_15m: Decimal | None = Field(default=None, gt=0)


class OrderPreviewResponse(BaseModel):
    approved: bool
    reason: str
    opportunity_id: str | None = None
    long_size_asset: Decimal | None = None
    short_size_asset: Decimal | None = None
    estimated_entry_long: Decimal | None = None
    estimated_entry_short: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    expected_net_apr_pct: float | None = None


class OrderExecuteRequest(OrderPreviewRequest):
    confirmation: str = Field(..., description="User must echo the word CONFIRM to proceed.")


class OrderExecuteResponse(BaseModel):
    success: bool
    long_order_id: str | None = None
    short_order_id: str | None = None
    position_id: str | None = None
    error: str | None = None


# ---- Risk gate (process-local singleton) -----------------------------------
# Real wiring will pass a long-lived RiskManager (singleton in app lifespan).
# For Fase 4 we use a fresh, paper-sized equity state per request.
def _build_risk_manager() -> RiskManager:
    return RiskManager(
        equity=EquityState(
            current_equity=Decimal("10000"),
            peak_equity=Decimal("10000"),
        ),
        daily=DailyRiskState(date=datetime.now(UTC).date()),
    )


# ---- Endpoints -------------------------------------------------------------

@router.post("/preview", response_model=OrderPreviewResponse)
async def preview_order(req: OrderPreviewRequest) -> OrderPreviewResponse:
    try:
        # Look up the most recent NEW opportunity for this asset+venue pair.
        async with db.session_factory() as session:
            opp = (await session.execute(
                select(Opportunity)
                .where(
                    Opportunity.asset == req.asset,
                    Opportunity.long_venue == req.long_venue,
                    Opportunity.short_venue == req.short_venue,
                    Opportunity.status == OpportunityStatus.NEW,
                )
                .order_by(Opportunity.created_at.desc())
                .limit(1)
            )).scalar_one_or_none()

        if opp is None:
            return OrderPreviewResponse(
                approved=False,
                reason=f"no NEW opportunity found for {req.asset} {req.long_venue}->{req.short_venue}",
            )

        risk = _build_risk_manager()
        verdict = risk.evaluate_entry(
            opportunity_net_apr_pct=opp.net_apr_pct,
            opportunity_asset=req.asset,
            atr_15m=req.atr_15m,
            entry_price=req.entry_price_long,
        )

        if not verdict.approved:
            return OrderPreviewResponse(approved=False, reason=verdict.reason, opportunity_id=opp.id)

        # Sizing: convert notional to base-asset quantity using the chosen entry price.
        # The entry price is supplied by the user (the WS payload does not carry
        # a mark price; we fetch that separately when live trading is enabled).
        # We never fall back to ``long_funding_rate`` because that is a per-period
        # rate (e.g. 0.0001), NOT a price — using it here would produce
        # notional/rate ~ 6M units, which is nonsensical.
        if req.entry_price_long is None or req.entry_price_long <= 0:
            return OrderPreviewResponse(approved=False, reason="entry_price_long required for sizing", opportunity_id=opp.id)
        if req.entry_price_short is None or req.entry_price_short <= 0:
            return OrderPreviewResponse(approved=False, reason="entry_price_short required for sizing", opportunity_id=opp.id)
        entry_long = req.entry_price_long
        quantity_asset = req.notional_usd / entry_long

        return OrderPreviewResponse(
            approved=True,
            reason=verdict.reason,
            opportunity_id=opp.id,
            long_size_asset=quantity_asset,
            short_size_asset=quantity_asset,
            estimated_entry_long=req.entry_price_long,
            estimated_entry_short=req.entry_price_short,
            stop_loss=verdict.suggested_stop_price,
            take_profit=verdict.suggested_take_profit_price,
            expected_net_apr_pct=float(opp.net_apr_pct),
        )


    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"preview_order failed: {exc}",
        ) from exc


@router.post("/execute", response_model=OrderExecuteResponse)
async def execute_order(req: OrderExecuteRequest) -> OrderExecuteResponse:
    try:
        if req.confirmation != "CONFIRM":
            return OrderExecuteResponse(success=False, error="confirmation must be the literal string 'CONFIRM'")
        if not settings.DRY_RUN:
            return OrderExecuteResponse(success=False, error="live trading not enabled in this profile (DRY_RUN=true)")

        # Re-run preview logic to get the same opportunity id and quantity.
        preview = await preview_order(req)
        if not preview.approved or preview.opportunity_id is None:
            return OrderExecuteResponse(success=False, error=preview.reason)

        if preview.long_size_asset is None:
            return OrderExecuteResponse(success=False, error="quantity could not be sized (missing entry_price_long)")

        entry_long = req.entry_price_long or Decimal("0")
        entry_short = req.entry_price_short or Decimal("0")
        if entry_long <= 0 or entry_short <= 0:
            return OrderExecuteResponse(success=False, error="entry_price_long and entry_price_short must be > 0")

        result = await ExecutionService().place_delta_neutral(
            opportunity_id=preview.opportunity_id,
            quantity=preview.long_size_asset,
            entry_price_long=entry_long,
            entry_price_short=entry_short,
        )
        return OrderExecuteResponse(
            success=result.success,
            long_order_id=result.long_order_id,
            short_order_id=result.short_order_id,
            position_id=result.position_id,
            error=result.error,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"execute_order failed: {exc}",
        ) from exc
