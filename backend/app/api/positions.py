"""GET /positions + GET /positions/history -- query the SQLAlchemy models."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.models import Opportunity, Position, PositionStatus, Trade, db

router = APIRouter()


class PositionOut(BaseModel):
    id: str
    asset: str
    long_venue: str
    short_venue: str
    quantity: float
    entry_spread_pct: float
    funding_collected: float
    unrealized_pnl: float
    opened_at: str
    status: str  # open | closed | liquidated


class TradeOut(BaseModel):
    id: str
    asset: str
    long_venue: str
    short_venue: str
    quantity: float
    realized_pnl: float
    funding_collected: float
    closed_at: str
    hold_duration_hours: float
    is_paper: bool


@router.get("", response_model=list[PositionOut])
async def list_open_positions() -> list[PositionOut]:
    """Currently open positions (status=OPEN).

    `entry_spread_pct` is derived from the linked Opportunity (1:1 via
    Position.opportunity_id FK). Position itself has no spread column --
    the spread lives on the opportunity that triggered the position.
    """
    try:
        async with db.session_factory() as session:
            rows = (await session.execute(
                select(Position, Opportunity.spread_pct.label("entry_spread_pct"))
                .join(Opportunity, Opportunity.id == Position.opportunity_id)
                .where(Position.status == PositionStatus.OPEN)
                .order_by(Position.opened_at.desc())
            )).all()
        return [
            PositionOut(
                id=p.id,
                asset=p.asset,
                long_venue=p.long_venue,
                short_venue=p.short_venue,
                quantity=float(p.quantity),
                entry_spread_pct=float(spread) if spread is not None else 0.0,
                funding_collected=float(p.funding_collected),
                unrealized_pnl=float(p.unrealized_pnl),
                opened_at=p.opened_at.isoformat() if p.opened_at else "",
                status=p.status.value if hasattr(p.status, "value") else str(p.status),
            )
            for p, spread in rows
        ]


    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"list_open_positions failed: {exc}".format(exc=exc),
        )
@router.get("/history", response_model=list[TradeOut])
async def list_closed_trades(
    limit: int = Query(default=100, ge=1, le=1000, description="Max trades to return"),
) -> list[TradeOut]:
    try:
        """Closed positions (trade history)."""
        async with db.session_factory() as session:
            rows = (await session.execute(
                select(Trade).order_by(Trade.closed_at.desc()).limit(limit)
            )).scalars().all()
        return [
            TradeOut(
                id=t.id,
                asset=t.asset,
                long_venue=t.long_venue,
                short_venue=t.short_venue,
                quantity=float(t.quantity),
                realized_pnl=float(t.realized_pnl),
                funding_collected=float(t.funding_collected),
                closed_at=t.closed_at.isoformat() if t.closed_at else "",
                hold_duration_hours=float(t.hold_duration_hours),
                is_paper=bool(t.is_paper),
            )
            for t in rows
        ]

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"list_closed_trades failed: {exc}".format(exc=exc),
        )
