"""
Auto-execute wire for the triangular daemon (Fase 9.4).

This module extends :mod:`scripts.run_tri_scanner` with the optional
auto-execute step. Three gates must ALL be True for a cycle to actually
fill against a live exchange:

    1. ``settings.DRY_RUN = False`` (Boris explicit confirmation).
    2. ``settings.TRIANGULAR_AUTO_EXECUTE = True`` (manual/auto switch).
    3. The cycle row is in :class:`TriangularOpportunityStatus.NEW` state.

When any gate is False, the helper is a no-op. The point is to keep
DRY_RUN default behavior identical to Fase 8.5 (publish-only, no
executor) so the existing 24h observation period is unaffected.

The executor wiring picks :class:`BinanceTriangularConnector` because
that's the only venue with API keys wired up today (Fase 9.2). Adding
Bybit/OKX later means a new connector + a per-venue routing table.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import select

from app.core.config import settings
from app.core.models import Triangle
from app.models import (
    TriangularOpportunity,
    TriangularOpportunityStatus,
    db,
)
from app.services.tri_executor import TriangularExecutor
from app.services.tri_live_connector import BinanceTriangularConnector

log = structlog.get_logger(__name__)


async def _resolve_auto_execute_flag() -> bool:
    """Read ``TRIANGULAR_AUTO_EXECUTE`` from the DB-backed settings.

    Returns the pydantic ``settings.TRIANGULAR_AUTO_EXECUTE`` value as
    a fallback when the DB lookup fails (cold start, network blip).
    Exposed as a module-level helper so unit tests can monkey-patch
    ``run_tri_scanner._resolve_auto_execute_flag`` without dealing
    with the real ``db.session_factory`` proxy.
    """
    try:
        from app.services.settings_service import SettingsService
        async with db.session_factory() as session:
            svc = SettingsService()
            return await svc.get_bool_cached(
                session, "TRIANGULAR_AUTO_EXECUTE",
                default=bool(getattr(settings, "TRIANGULAR_AUTO_EXECUTE", False)),
            )
    except Exception as e:  # pragma: no cover - best-effort fallback
        log.warning(
            "tri_scanner.auto_execute_resolve_failed",
            error=str(e),
            note="falling back to pydantic settings.TRIANGULAR_AUTO_EXECUTE",
        )
        return bool(getattr(settings, "TRIANGULAR_AUTO_EXECUTE", False))


async def auto_execute_pending() -> int:
    """Pick up NEW opportunities and route them through the executor.

    Gates (Fase 8.7):
        ``DRY_RUN false + TRIANGULAR_AUTO_EXECUTE true`` → execute.
        Either gate false → no-op.

    ``TRIANGULAR_AUTO_EXECUTE`` is hot-read from the DB via
    :func:`_resolve_auto_execute_flag` so a dashboard flip takes effect
    on the next scan tick. ``DRY_RUN`` stays on the pydantic settings
    singleton because changing it requires an operator confirmation
    (Boris explicit policy). The flag resolver is a module-level
    helper to keep this function easily testable without monkey-patching
    the SettingsService.

    Returns the number of cycles attempted. The function never raises
    on per-cycle errors - each cycle is wrapped in its own try/except so
    the daemon's main loop survives.

    Designed to be called once per scan iteration after ``scan_tri_once``.
    """

    auto_execute_db = await _resolve_auto_execute_flag()

    if settings.DRY_RUN or not auto_execute_db:
        log.info(
            "tri_auto_execute.skipped",
            dry_run=settings.DRY_RUN,
            auto_execute=auto_execute_db,
        )
        return 0

    pending = await _fetch_pending_cycles()
    if not pending:
        log.info("tri_auto_execute.no_pending")
        return 0

    executor = _build_executor()
    attempted = 0
    for opp in pending:
        attempted += 1
        try:
            triangle = _opportunity_to_triangle(opp)
            result = await executor.execute_triangle(triangle=triangle)
            if result.success:
                await _mark_cycle_executed(opp.id, TriangularOpportunityStatus.EXECUTED)
                log.info(
                    "tri_auto_execute.success",
                    opportunity_id=opp.id, venue=opp.venue,
                    edge_bps=str(opp.edge_bps),
                )
            else:
                await _mark_cycle_executed(opp.id, TriangularOpportunityStatus.REJECTED)
                log.warning(
                    "tri_auto_execute.failed",
                    opportunity_id=opp.id, venue=opp.venue,
                    edge_bps=str(opp.edge_bps), error=result.error,
                )
        except Exception as e:
            # Defense in depth: never let a single cycle kill the daemon.
            log.error(
                "tri_auto_execute.exception",
                opportunity_id=opp.id, error=str(e),
            )
    return attempted


async def _fetch_pending_cycles() -> list[Any]:
    """Return NEW TriangularOpportunity rows eligible for auto-execute.

    We bound the batch size to keep each scan iteration bounded: at most
    ``MAX_AUTO_PER_SCAN`` rows per call. New rows from this scan are
    always at the head of the ORDER BY detected_at DESC, so the
    freshness property holds.
    """
    MAX_AUTO_PER_SCAN = 5
    async with db.session_factory() as session:
        rows = (
            await session.execute(
                select(TriangularOpportunity)
                .where(TriangularOpportunity.status == TriangularOpportunityStatus.NEW)
                .order_by(TriangularOpportunity.detected_at.desc())
                .limit(MAX_AUTO_PER_SCAN)
            )
        ).scalars().all()
        # Detach from session so the executor can mutate the row in its
        # own session without conflict.
        for r in rows:
            session.expunge(r)
        return list(rows)


def _build_executor() -> TriangularExecutor:
    """Construct the executor with the live Binance connector.

    For DRY_RUN production tests, the user passes a custom connector
    to the executor directly; the daemon code path here is live-only.
    The connector requires API keys configured at the exchange object
    level (passed by the caller, e.g. ``app.services.exchanges``).
    """
    from app.services.exchanges import ExchangeClient  # lazy import: heavy

    exchange = ExchangeClient("binanceusdm").exchange
    connector = BinanceTriangularConnector(exchange=exchange)
    return TriangularExecutor(connector=connector)


async def _mark_cycle_executed(
    opp_id: str,
    new_status: TriangularOpportunityStatus,
) -> None:
    """Flip an opportunity row's status to EXECUTED or REJECTED.

    Idempotent: if the row is already in a terminal state (EXECUTED /
    REJECTED / EXPIRED), the UPDATE is a no-op. This protects against
    double-execution if the daemon runs twice against the same row.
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
            return  # already terminal
        row.status = new_status
        if new_status == TriangularOpportunityStatus.EXECUTED:
            row.notes = f"executed_at={datetime.now(UTC).isoformat()}"
        else:
            row.notes = f"rejected_at={datetime.now(UTC).isoformat()}"
        await session.commit()


def _opportunity_to_triangle(opp: TriangularOpportunity) -> Triangle:
    """Materialise a Triangle from a persisted TriangularOpportunity.

    The detector stores the cycle legs as 3 separate columns; we need
    the Triangle namedtuple for the executor's input. Floats come back
    from Numeric columns as Decimal (Fase 8.4 invariant) so we round
    via the column type.
    """
    return Triangle(
        venue=opp.venue,
        legs=(opp.leg0_symbol, opp.leg1_symbol, opp.leg2_symbol),
        edge_bps=float(opp.edge_bps),
        gross_edge_bps=float(opp.gross_edge_bps),
        suggested_size_usdt=Decimal(str(opp.suggested_size_usdt)),
    )


__all__ = ["auto_execute_pending"]
