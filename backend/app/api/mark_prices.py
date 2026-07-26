"""GET /api/mark-prices -- public mark/last prices for the dashboard modal.

Reads from the cached MarkPriceService. Both venues are queried in
parallel; failures of one venue don't fail the other.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.mark_prices import MarkPriceSnapshot, get_default_service

router = APIRouter(tags=["mark-prices"])


def _snapshot_to_dict(snap: MarkPriceSnapshot | None) -> dict | None:
    if snap is None:
        return None
    return {
        "venue": snap.venue,
        "ccxt_id": snap.ccxt_id,
        "symbol": snap.symbol,
        "last": snap.last,
        "bid": snap.bid,
        "ask": snap.ask,
        "mark": snap.mark,
        "reference_price": snap.reference_price,
        "ts": snap.ts,
    }


@router.get("/mark-prices")
async def get_mark_prices(
    long_venue: str = Query(..., description="Canonical venue id of the long leg (e.g. binanceusdm)"),
    short_venue: str = Query(..., description="Canonical venue id of the short leg (e.g. bybit)"),
    symbol: str = Query(..., description="Symbol to query on both venues (ccxt swap form, e.g. BTC/USDT:USDT)"),
) -> dict:
    try:
        svc = get_default_service()
        snaps = await svc.get_many_async([(long_venue, symbol), (short_venue, symbol)])
        return {
            "symbol": symbol,
            "long": _snapshot_to_dict(snaps[0]),
            "short": _snapshot_to_dict(snaps[1]),
        }
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"get_mark_prices failed: {exc}",
        ) from exc
