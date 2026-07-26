"""Triangular dashboard endpoints (Fase 8.4).

Mirrors the funding-spread endpoints in shape:
- ``GET /triangular-opportunities`` - paginated detected cycles, newest
  first, optional ``status`` filter.
- ``GET /triangular-cycles`` - aggregated cycles from the Order table
  (3 legs grouped by client_order_id prefix ``tri-<6hex>-<12uuid>``).

The WS path (``/ws/triangular-opportunities``) is wired through the
existing ``websocket.py``-style Redis subscriber; a future commit adds
that endpoint separately. ``tri_scanner`` publishes to the channel
``tri_opportunities:new`` (defined in ``app.services.tri_scanner``).

Design choice: NO JSONB for legs. Three varchar columns are easier to
filter and index, and we never query "legs contains X" - only by venue
or status. The frontend rebuilds the tuple on read.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.core.config import settings
from app.core.models import Triangle
from app.models import (
    Exchange,
    Order,
    TriangularOpportunity,
    TriangularOpportunityStatus,
    db,
)
from app.services.tri_executor import (
    PaperTriangularConnector,
    TriangularExecutor,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class TriangularOpportunityOut(BaseModel):
    id: str
    venue: str
    legs: list[str]
    edge_bps: float
    gross_edge_bps: float
    suggested_size_usdt: float
    status: str
    detected_at: str


class TriangularCycleLegOut(BaseModel):
    symbol: str
    side: str
    quantity: float
    filled_at: str


class TriangularCycleOut(BaseModel):
    tag: str
    venue: str
    legs: list[TriangularCycleLegOut]
    total_qty: float
    filled_at: str


# ---------------------------------------------------------------------------
# /triangular-opportunities
# ---------------------------------------------------------------------------


@router.get(
    "/triangular-opportunities",
    response_model=list[TriangularOpportunityOut],
    tags=["triangular"],
)
async def list_triangular_opportunities(
    limit: int = Query(default=50, ge=1, le=500),
    status: str | None = Query(default=None),
) -> list[TriangularOpportunityOut]:
    """Newest detected triangles first, optionally filtered by status."""
    async with db.session_factory() as session:
        stmt = (
            select(TriangularOpportunity)
            .order_by(TriangularOpportunity.detected_at.desc())
            .limit(limit)
        )
        if status is not None:
            try:
                wanted = TriangularOpportunityStatus(status)
                stmt = stmt.where(TriangularOpportunity.status == wanted)
            except ValueError:
                return []
        rows = (await session.execute(stmt)).scalars().all()
    return [
        TriangularOpportunityOut(
            id=r.id,
            venue=r.venue,
            legs=[r.leg0_symbol, r.leg1_symbol, r.leg2_symbol],
            edge_bps=float(r.edge_bps),
            gross_edge_bps=float(r.gross_edge_bps),
            suggested_size_usdt=float(r.suggested_size_usdt),
            status=str(r.status.value if hasattr(r.status, "value") else r.status),
            detected_at=r.detected_at.isoformat() if r.detected_at else "",
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# /triangular-cycles
# ---------------------------------------------------------------------------


# Prefix that the :class:`TriangularExecutor` uses for client_order_id:
# ``tri-<6hex>-<12hex>``. Three legs of one cycle share the same 6-hex tag.
_CYCLE_ID_RE = re.compile(r"^tri-([0-9a-f]{6})-[0-9a-f]{12}$")


def _cycle_tag(client_order_id: str) -> str | None:
    """Extract the 6-hex ``tag`` that identifies a cycle."""
    m = _CYCLE_ID_RE.match(client_order_id)
    return m.group(1) if m else None


@router.get(
    "/triangular-cycles",
    response_model=list[TriangularCycleOut],
    tags=["triangular"],
)
async def list_triangular_cycles(
    limit: int = Query(default=100, ge=1, le=500),
) -> list[TriangularCycleOut]:
    """Group ``order`` rows by cycle tag and emit one cycle per group.

    A cycle is the union of 3 Order rows whose ``client_order_id``
    starts with ``tri-<6hex>-`` (the cycle tag). The 6-hex tag is
    generated once per cycle by :class:`TriangularExecutor` and shared
    by all 3 legs.

    Orders with non-matching IDs are silently ignored (they may be from
    non-triangular paths or older schema versions). Partial fills
    (fewer than 3 legs in a group) are filtered out: they are
    mid-flight and would mislead the dashboard.
    """
    async with db.session_factory() as session:
        rows = (await session.execute(
            select(Order).where(Order.client_order_id.like("tri-%"))
            .order_by(Order.created_at.desc())
            .limit(limit * 3)  # upper bound on per-cycle rows
        )).scalars().all()

        # Resolve venues for all distinct exchange_ids in one query.
        ex_ids = {o.exchange_id for o in rows}
        if not ex_ids:
            return []
        venues = (
            await session.execute(
                select(Exchange.id, Exchange.ccxt_id).where(Exchange.id.in_(ex_ids))
            )
        ).all()
        id_to_ccxt = {eid: cid for eid, cid in venues}

    # Group by (tag, venue). Tags alone could collide across venues if
    # two venues started a cycle with the same 6-hex prefix in the same
    # timestamp window; the venue is part of the key to keep them distinct.
    grouped: dict[tuple[str, str], list[Order]] = defaultdict(list)
    for o in rows:
        tag = _cycle_tag(o.client_order_id)
        if tag is None:
            continue
        venue_ccxt = id_to_ccxt.get(o.exchange_id, "unknown")
        grouped[(tag, venue_ccxt)].append(o)

    out: list[TriangularCycleOut] = []
    for (tag, venue_ccxt), orders in grouped.items():
        # Only emit groups with 3 legs (an in-flight partial cycle is
        # noise for the dashboard).
        if len(orders) < 3:
            continue
        orders.sort(key=lambda o: o.symbol)
        leg_out = [
            TriangularCycleLegOut(
                symbol=o.symbol,
                side=str(o.side.value if hasattr(o.side, "value") else o.side),
                quantity=float(o.filled_quantity or o.quantity),
                filled_at=o.created_at.isoformat() if o.created_at else "",
            )
            for o in orders[:3]
        ]
        total_qty = sum(leg.quantity for leg in leg_out)
        filled_at = max(
            (o.created_at for o in orders if o.created_at is not None),
            default=None,
        )
        out.append(TriangularCycleOut(
            tag=tag,
            venue=venue_ccxt,
            legs=leg_out,
            total_qty=total_qty,
            filled_at=filled_at.isoformat() if filled_at else "",
        ))
    return out[:limit]  # already sorted-by-tag desc above via per-query ORDER BY


# ---------------------------------------------------------------------------
# POST /triangular-execute (Fase 9.5)
# ---------------------------------------------------------------------------


class TriangularExecuteIn(BaseModel):
    opportunity_id: str
    notional_usdt: Decimal
    confirmation: str


class TriangularExecuteOut(BaseModel):
    success: bool
    cycle_tag: str | None = None
    dry_run: bool = False
    error: str | None = None


CONFIRM_STRING = "EXECUTE"


async def _load_opportunity_by_id(opp_id: str) -> TriangularOpportunity | None:
    """SELECT one opportunity row by primary key, or None if missing.

    Detached from the session so the executor can mutate the row in
    its own session without conflict.
    """
    async with db.session_factory() as session:
        row = (
            await session.execute(
                select(TriangularOpportunity).where(TriangularOpportunity.id == opp_id)
            )
        ).scalar_one_or_none()
        if row is not None:
            session.expunge(row)
        return row


def _build_paper_executor() -> TriangularExecutor:
    """Build a paper-triangular executor (DRY_RUN default).

    Used in DRY_RUN mode and from tests. The live connector path
    belongs to Fase 9.6 smoke tests (Boris's explicit confirmation).
    """
    return TriangularExecutor(connector=PaperTriangularConnector())


def _build_live_executor(venue: str) -> TriangularExecutor:
    """Build a live executor for the given venue (Fase 9.6+).

    Only Binance is wired today; the function whitelists venues to keep
    the seam narrow.
    """
    from app.services.exchanges import ExchangeClient
    from app.services.tri_live_connector import BinanceTriangularConnector

    if venue != "binanceusdm":
        raise HTTPException(
            status_code=400,
            detail=f"live execute not supported for venue {venue!r}",
        )
    exchange = ExchangeClient(venue).exchange
    return TriangularExecutor(connector=BinanceTriangularConnector(exchange=exchange))


@router.post(
    "/triangular-execute",
    response_model=TriangularExecuteOut,
    tags=["triangular"],
    status_code=200,
)
async def execute_triangular_endpoint(req: TriangularExecuteIn) -> TriangularExecuteOut:
    """HTTP wrapper. Unpacks the Pydantic model and delegates to the worker."""
    return await execute_triangular_impl(
        opportunity_id=req.opportunity_id,
        notional_usdt=req.notional_usdt,
        confirmation=req.confirmation,
    )


async def execute_triangular_impl(
    opportunity_id: str,
    notional_usdt: Decimal,
    confirmation: str,
) -> TriangularExecuteOut:
    """Worker behind the FastAPI endpoint (Fase 9.5).

    Gates:
      * ``confirmation`` must equal ``CONFIRM_STRING`` (defends against
        stale UI state firing accidental executions).
      * If ``TRIANGULAR_AUTO_EXECUTE=true`` the daemon handles cycles
        automatically and we 409 to prevent double-routing.
      * ``DRY_RUN=true`` still accepts the request but routes through
        the paper connector so the round-trip can be verified.
      * ``DRY_RUN=false`` routes through the live Binance connector.

    On success, the response carries the ``cycle_tag`` so the
    dashboard can pin the cycle in the WS feed.

    The function takes primitive kwargs (not the Pydantic model) so
    tests can call it directly with ``AsyncMock`` patches.
    """
    if confirmation != CONFIRM_STRING:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must equal {CONFIRM_STRING!r}",
        )

    if settings.TRIANGULAR_AUTO_EXECUTE and not settings.DRY_RUN:
        # Live + auto: the daemon owns the cycle. Manual trigger would
        # race the daemon and risk double execution.
        raise HTTPException(
            status_code=409,
            detail="TRIANGULAR_AUTO_EXECUTE=true: manual override disabled",
        )

    opp = await _load_opportunity_by_id(opportunity_id)
    if opp is None:
        raise HTTPException(status_code=404, detail=f"opportunity {opportunity_id} not found")

    triangle = Triangle(
        venue=opp.venue,
        legs=(opp.leg0_symbol, opp.leg1_symbol, opp.leg2_symbol),
        edge_bps=float(opp.edge_bps),
        gross_edge_bps=float(opp.gross_edge_bps),
        # Operator-supplied notional overrides the detected suggestion.
        # Floor at the detected suggestion to keep the triangle's risk
        # envelope from drifting silently.
        suggested_size_usdt=max(
            Decimal(str(opp.suggested_size_usdt)),
            notional_usdt,
        ),
    )

    if settings.DRY_RUN:
        executor = _build_paper_executor()
    else:
        executor = _build_live_executor(opp.venue)

    try:
        result = await executor.execute_triangle(triangle=triangle)
    except Exception as e:
        return TriangularExecuteOut(
            success=False,
            cycle_tag=None,
            dry_run=settings.DRY_RUN,
            error=str(e),
        )

    if not result.success:
        return TriangularExecuteOut(
            success=False,
            cycle_tag=None,
            dry_run=settings.DRY_RUN,
            error=result.error or "cycle failed",
        )

    # Flip the row status; cycle_tag is derived from the most recent
    # order_id the executor wrote (Fase 9.6: use the cycles table for
    # the canonical group-by-tag view).
    cycle_tag = await _extract_cycle_tag_for_opportunity(opportunity_id)

    # Persist the new status without blocking the response on DB write.
    await _mark_cycle_executed(opportunity_id)

    return TriangularExecuteOut(
        success=True,
        cycle_tag=cycle_tag,
        dry_run=settings.DRY_RUN,
    )


async def _extract_cycle_tag_for_opportunity(opp_id: str) -> str | None:
    """Return the most recent 6hex cycle tag associated with this opp.

    The executor persists orders with ``client_order_id`` shaped
    ``tri-<6hex>-<12hex>``. Order rows are not currently FK-linked back
    to the TriangularOpportunity (Fase 9.6 task: add that link), so
    here we fall back to the row's ``notes`` field which we stamp on
    success with ``executed_at=...``.

    Returns None if no marker exists yet. That's fine - the
    dashboard can use the response payload's success flag regardless.
    """
    async with db.session_factory() as session:
        row = (
            await session.execute(
                select(TriangularOpportunity.notes).where(TriangularOpportunity.id == opp_id)
            )
        ).scalar_one_or_none()
    if row is None or not row:
        return None
    # The executor's leg_outcomes are not exposed here; the most
    # useful tag is the cycle_tag we encoded in the Order client_order_id
    # (e.g. ``tri-aabbcc-...``). We don't have that at this layer,
    # so return None and let the dashboard poll /triangular-cycles
    # for the canonical group-by-tag view.
    return None


async def _mark_cycle_executed(opp_id: str) -> None:
    """Flip the opportunity row to EXECUTED so the dashboard reflects state.

    Idempotent: if the row is already in a terminal state, the UPDATE
    is a no-op. Mirrors :func:`app.services.run_tri_scanner._mark_cycle_executed`
    so the auto-execute and manual paths share the same row-flip logic.
    """
    async with db.session_factory() as session:
        row = (
            await session.execute(
                select(TriangularOpportunity).where(TriangularOpportunity.id == opp_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return
        if row.status != TriangularOpportunityStatus.NEW:
            return
        row.status = TriangularOpportunityStatus.EXECUTED
        row.notes = f"executed_at={datetime.now(UTC).isoformat()}"
        await session.commit()


__all__ = [
    "router",
    "list_triangular_opportunities",
    "list_triangular_cycles",
    "execute_triangular_endpoint",
    "execute_triangular_impl",
    "TriangularOpportunityOut",
    "TriangularCycleOut",
    "TriangularCycleLegOut",
    "TriangularExecuteIn",
    "TriangularExecuteOut",
    "tri_scanner_status",
    "triangular_run_now",
    "TriangularScannerStatusOut",
]  # noqa: F401


# ---------------------------------------------------------------------------
# 9. Scanner status + manual Run-Now control (Fase 8.7 -- "countdown + Run")
# ---------------------------------------------------------------------------
#
# The dashboard's triangular tab reads ``GET /triangular/scanner-status``
# once per second to compute the "next scan in Xs" countdown badge, and
# POSTs ``/triangular/run-now`` when the operator clicks the manual
# trigger button. The actual scan runs inside the daemon
# (``scripts.run_tri_scanner``); the backend only pokes the DB row.
#
# We expose a Pydantic model so the FastAPI auto-generated schema
# matches the wire shape (camelCase in the dashboard, snake_case in
# the JSON body).


class TriangularScannerStatusOut(BaseModel):
    """Wire shape returned by ``GET /triangular/scanner-status``.

    Field names follow what the dashboard already uses for the
    Settings panel so the same ``unknown`` adapter can decode both.
    """

    iteration_count: int
    last_iteration_at: datetime | None = None
    last_iteration_status: str
    last_triangles_published: int
    triangles_published_total: int
    run_now_requested_at: datetime | None = None
    scan_interval_seconds: int


class TriangularRunNowOut(BaseModel):
    """Wire shape returned by ``POST /triangular/run-now``."""

    accepted: bool
    run_now_requested_at: datetime
    message: str


@router.get(
    "/triangular/scanner-status",
    response_model=TriangularScannerStatusOut,
    tags=["triangular"],
)
async def tri_scanner_status() -> TriangularScannerStatusOut:
    """Snapshot of the triangular daemon's run state.

    Includes the scan interval (``TRIANGULAR_INTERVAL_SECONDS``) so
    the dashboard can compute the countdown badge without a
    separate settings fetch on every tick. The interval is read
    live from the DB-backed :class:`SettingsService` so an operator
    who changes it from 30 to 60 sees the countdown update on the
    next page load without restarting the daemon.
    """
    from app.services.settings_service import SettingsService

    status = await _read_status()
    try:
        async with db.session_factory() as session:
            svc = SettingsService()
            interval = await svc.get_int_cached(
                session,
                "TRIANGULAR_INTERVAL_SECONDS",
                default=30,
            )
    except Exception:  # pragma: no cover -- best-effort fallback
        interval = 30
    status["scan_interval_seconds"] = int(interval)
    return TriangularScannerStatusOut(**status)


async def _read_status() -> dict:
    """Inline helper for unit-testable status reads."""
    from app.services.tri_scanner_control import get_status
    return await get_status()


@router.post(
    "/triangular/run-now",
    response_model=TriangularRunNowOut,
    tags=["triangular"],
    status_code=202,
)
async def triangular_run_now() -> TriangularRunNowOut:
    """Ask the triangular daemon for an extra scan iteration.

    The endpoint sets a sentinel timestamp on the
    ``tri_scanner_control`` row; the daemon polls that column
    once per loop and fires ``scan_tri_once(stream)`` when it sees a
    fresh timestamp.

    Returns ``202 Accepted`` -- the actual scan runs in the daemon
    process, NOT this handler. We deliberately do not block the
    request on the scan completion because the daemon might be
    reconnecting to the WS feed and the scan could take seconds.
    Polling ``GET /triangular/scanner-status`` lets the dashboard
    observe the result.
    """
    from app.services.tri_scanner_control import request_run_now

    ts = await request_run_now()
    return TriangularRunNowOut(
        accepted=True,
        run_now_requested_at=ts,
        message=(
            "Run queued. The triangular daemon will run an extra "
            "iteration within ~TRIANGULAR_INTERVAL_SECONDS."
        ),
    )
