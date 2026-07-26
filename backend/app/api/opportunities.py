"""
GET /opportunities -- returns the latest detected opportunities from the DB.

The scanner persists Opportunity rows; this endpoint reads them back, newest
first, with a hard cap (default 50, max 500). The live WebSocket on
``/ws/opportunities`` is the streaming counterpart for incremental updates.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.models import Opportunity, OpportunityStatus, db

router = APIRouter()


class OpportunityOut(BaseModel):
    id: str
    asset: str
    long_venue: str
    short_venue: str
    long_symbol: str
    short_symbol: str
    long_funding_rate: float
    short_funding_rate: float
    spread_pct: float
    net_apr_pct: float
    min_volume_usd: float
    status: str
    detected_at: str
    expires_at: str


@router.get("", response_model=list[OpportunityOut])
async def list_opportunities(
    limit: int = Query(default=50, ge=1, le=500, description="Max opportunities to return"),
    status: str | None = Query(default=None, description="Filter by status (new/executed/expired/rejected)"),
) -> list[OpportunityOut]:
    async with db.session_factory() as session:
        stmt = select(Opportunity).order_by(Opportunity.created_at.desc()).limit(limit)
        if status is not None:
            try:
                stmt = stmt.where(Opportunity.status == OpportunityStatus(status))
            except ValueError:
                return []
        rows = (await session.execute(stmt)).scalars().all()
    out: list[OpportunityOut] = []
    for r in rows:
        out.append(OpportunityOut(
            id=r.id,
            asset=r.asset,
            long_venue=r.long_venue,
            short_venue=r.short_venue,
            long_symbol=r.long_symbol,
            short_symbol=r.short_symbol,
            long_funding_rate=float(r.long_funding_rate),
            short_funding_rate=float(r.short_funding_rate),
            spread_pct=float(r.spread_pct),
            net_apr_pct=float(r.net_apr_pct),
            min_volume_usd=float(r.min_volume_usd),
            status=str(r.status.value if hasattr(r.status, "value") else r.status),
            detected_at=r.created_at.isoformat() if r.created_at else "",
            expires_at=r.expires_at.isoformat() if r.expires_at else "",
        ))
    return out


@router.get("/latest", response_model=OpportunityOut | None)
async def latest_opportunity() -> OpportunityOut | None:
    """Most recent opportunity, or null if none yet."""
    try:
        rows = await list_opportunities(limit=1)
        return rows[0] if rows else None

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"latest_opportunity failed: {exc}".format(exc=exc),
        )
