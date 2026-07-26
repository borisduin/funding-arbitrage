"""Triangular scanner service (Fase 8.2).

Mirrors ``app.services.scanner`` DNA: pull a state snapshot from the
:class:`OrderbookStream` (which is driven by ccxt WS in another task),
classify the universe via :func:`app.core.triangular.detect_triangles`,
filter by the existing :class:`RiskManager` gate, then publish qualifying
cycles on a dedicated Redis channel.

DESIGN DECISIONS
================
- Same shape as ``scanner.scan_once``: a coroutine that returns an int =
  number of triangles published. ``run_loop`` mirrors ``run_loop`` in the
  funding scanner with its own interval setting
  (``settings.TRIANGULAR_INTERVAL_SECONDS``).
- The ``OrderbookStream`` is INJECTED from the caller (see ``tri_scanner
  script``). The scanner does not own the stream; we read a snapshot at
  scan time, the stream keeps flowing in its own task.
- The risk gate uses :func:`RiskManager.evaluate_entry` with a synthetic
  ``net_apr_pct`` derived from the triangle's edge_bps. A triangular
  cycle captures edge once (sub-second); we model that as ``edge_bps /
  100`` % "spread" so the existing threshold semantics
  (``SCANNER_MIN_SPREAD_PCT``) apply uniformly.
- A dedicated Redis channel ``tri_opportunities:new`` keeps triangular
  signals separate from the funding channel. The WS frontend (Fase 8.4)
  subscribes to both.

TESTING STRATEGY
================
Unit tests mock ``OrderbookStream`` + ``detect_triangles`` + Redis. End
to end smoke tests against a real WS feed are manual (docker logs).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

import redis.asyncio as aioredis
import structlog

from app.core.config import settings
from app.core.models import TopOfBook, Triangle
from app.core.triangular import detect_triangles
from app.metrics import (
    OPPORTUNITIES_PUBLISHED_TOTAL,
    TRIANGLES_DETECTED_TOTAL,
    TRIANGLES_PUBLISHED_TOTAL,
    TRIANGLES_REJECTED_TOTAL,
)
from app.models import (
    TriangularOpportunity,
    TriangularOpportunityStatus,
    db,
)
from app.risk.risk_manager import (
    EquityState,
    RiskManager,
    RiskVerdict,
)
from app.services.orderbook_stream import OrderbookStream
from app.services.settings_service import SettingsService
from app.services.tri_executor import TriangularExecutor

# Re-exported so tests can monkeypatch ``tri_scanner.OrderbookStream``
# without having to import the symbol separately. The connector is also
# re-exported for parity (the future run-loop wires a real connector).
__all__ = [
    "OrderbookStream",
    "TriangularExecutor",
    "scan_tri_once",
    "run_loop",
    "triangle_to_publish_dict",
    "persist_and_publish",
    "_build_risk_manager",
    "_evaluate_triangle",
    "_universe_from_snapshot",
    "_verdict_bucket",
    "CHANNEL",
    "MAX_PERSISTED_PER_SCAN",
]  # noqa: F401
log = structlog.get_logger(__name__)


# Single source of truth for the Redis channel name. Mirrors the funding
# scanner's CHANNEL constant but for triangular signals. The WS frontend
# (Fase 8.4) subscribes to this channel.
CHANNEL = "tri_opportunities:new"

# Cap on triangles persisted per scan iteration. Triangular cycles close
# in sub-second windows so this is conservatively high; the detector at
# scale will emit a few per minute at most on a single venue.
MAX_PERSISTED_PER_SCAN = 50


# ---------------------------------------------------------------------------
# Protocol: what the scanner needs from a streaming state source
# ---------------------------------------------------------------------------


class _SnapshotSource(Protocol):
    """Structural type for any object with a thread-safe snapshot() method.

    The OrderbookStream conforms by duck-typing - we don't make this a
    base class because tests pass simple stubs and OrderbookStream lives
    in a different module.
    """

    def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_risk_manager() -> RiskManager:
    """Build a RiskManager with default per-day state.

    In production this would be loaded from the risk vault (persistent
    pnl counters). For Fase 8.2 we reset daily at every scan start -
    acceptable because DRY_RUN mode never accumulates real PnL.
    """
    equity = EquityState(
        current_equity=Decimal(str(settings.RISK_PER_TRADE_PCT * 1000)),
        peak_equity=Decimal(str(settings.RISK_PER_TRADE_PCT * 1000)),
    )
    return RiskManager(equity=equity)


def _evaluate_triangle(rm: RiskManager, tri: Triangle, min_edge_bps: float) -> RiskVerdict:
    """Translate a Triangle into a RiskManager decision.

    Triangular cycles capture edge in basis points one-shot, so we pass
    ``edge_bps`` directly against ``min_edge_bps`` (caller-supplied --
    comes from SettingsService for hot-reload), NOT the
    annualised-percent threshold that ``evaluate_entry`` uses.

    Returns the same :class:`RiskVerdict` shape as ``evaluate_entry`` so
    the scanner's filter logic stays uniform.
    """
    return rm.evaluate_triangle(
        edge_bps=Decimal(str(tri.edge_bps)),
        venue=tri.venue,
        min_edge_bps=Decimal(str(min_edge_bps)),
    )


def _universe_from_snapshot(
    snap: dict[str, dict[str, tuple[Decimal, Decimal]]],
) -> list[TopOfBook]:
    """Build the ``TopOfBook`` universe the detector expects.

    The detector works on a flat ``TopOfBook`` list, one per venue. We
    emit one ``TopOfBook`` per venue that has at least one entry.
    """
    return [
        TopOfBook(venue=venue, book=dict(symbols))
        for venue, symbols in snap.items()
        if symbols
    ]


def triangle_to_publish_dict(tri: Triangle) -> dict[str, Any]:
    """Serialise one Triangle to the JSON we publish on Redis and over WS.

    The frontend (Fase 8.4) types ``edge_bps`` / ``gross_edge_bps`` as
    ``number`` and the legs as a list of strings, matching the ccxt
    symbol format the scanner consumes.
    """
    return {
        "venue": tri.venue,
        "legs": list(tri.legs),
        "edge_bps": float(tri.edge_bps),
        "gross_edge_bps": float(tri.gross_edge_bps),
        "suggested_size_usdt": float(tri.suggested_size_usdt),
        "detected_at": datetime.now(UTC).isoformat(),
    }


# ---------------------------------------------------------------------------
# Persistence + publish
# ---------------------------------------------------------------------------


async def persist_and_publish(
    tri: Triangle,
    redis_client: aioredis.Redis | None,
) -> None:
    """Persist the triangle to the DB and publish to Redis (Fase 8.4).

    The DB row is the source of truth for the dashboard; Redis is the
    streaming fan-out for WS clients. A Redis outage must NOT block
    persistence - the dashboard still works from a polling read; only
    the live-stream is degraded.

    Status is set to NEW at detection time. The TriangularExecutor (when
    it runs) flips it to EXECUTED via a separate UPDATE (Fase 9+ where
    the executor is wired into the scanner loop).
    """
    row_id: str | None = None
    try:
        async with db.session_factory() as session:
            row = TriangularOpportunity(
                venue=tri.venue,
                leg0_symbol=tri.legs[0],
                leg1_symbol=tri.legs[1],
                leg2_symbol=tri.legs[2],
                edge_bps=Decimal(str(tri.edge_bps)),
                gross_edge_bps=Decimal(str(tri.gross_edge_bps)),
                suggested_size_usdt=tri.suggested_size_usdt,
                status=TriangularOpportunityStatus.NEW,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            row_id = row.id
    except Exception as e:
        log.warning(
            "tri_scanner.triangle.persist_failed",
            venue=tri.venue, error=str(e),
        )

    if redis_client is not None:
        try:
            payload = triangle_to_publish_dict(tri)
            if row_id is not None:
                payload["id"] = row_id
            text = json.dumps(payload, default=str)
            await redis_client.publish(CHANNEL, text)
            OPPORTUNITIES_PUBLISHED_TOTAL.labels(asset=tri.venue).inc()
            TRIANGLES_PUBLISHED_TOTAL.labels(venue=tri.venue).inc()
            log.info(
                "tri_scanner.triangle.published",
                venue=tri.venue, channel=CHANNEL,
                edge_bps=tri.edge_bps, id=row_id,
            )
        except Exception as e:
            log.warning(
                "tri_scanner.triangle.publish_failed",
                venue=tri.venue, error=str(e),
            )


# ---------------------------------------------------------------------------
# Public API: scan_tri_once + run_loop
# ---------------------------------------------------------------------------


async def scan_tri_once(stream: _SnapshotSource) -> int:
    """One scan iteration. Returns the number of triangles published.

    Args:
        stream: any object exposing ``snapshot()`` returning a
            ``{venue: {symbol: (bid, ask)}}`` dict. In production this
            is the OrderbookStream; in tests it is a stub.

    Pipeline:
        1. Pull a thread-safe snapshot from the stream.
        2. Run :func:`detect_triangles` on the universe using the
           ``TRIANGULAR_FEE_BPS`` and ``TRIANGULAR_MIN_EDGE_BPS`` rows
           in ``app_settings`` (DB-backed hot-reload).
        3. For each detected triangle: run the risk gate. The triangle
           is published only if the gate approves.
    """
    redis_client: aioredis.Redis | None = None
    try:
        redis_client = aioredis.from_url(
            settings.REDIS_URL, decode_responses=True,
        )
    except Exception as e:
        log.warning("tri_scanner.redis.connect_failed", error=str(e))

    # ---- Hot-reload from SettingsService (Fase 8.7) ----
    # The scanner reads from the TTL cache (5s) so we don't pound Postgres
    # on every scan tick. A dashboard edit will be visible within
    # ``ttl_seconds`` (or immediately after ``POST /settings/{key}/reload``).
    async with db.session_factory() as session:
        svc = SettingsService()
        try:
            fee_bps = await svc.get_int_cached(
                session, "TRIANGULAR_FEE_BPS", default=10,
            )
        except Exception:
            fee_bps = int(getattr(settings, "TRIANGULAR_FEE_BPS", 10))
        try:
            min_edge_bps = await svc.get_float_cached(
                session, "TRIANGULAR_MIN_EDGE_BPS", default=30.0,
            )
        except Exception:
            min_edge_bps = float(getattr(settings, "TRIANGULAR_MIN_EDGE_BPS", 30.0))

    snap = stream.snapshot()
    universe = _universe_from_snapshot(snap)

    try:
        triangles = detect_triangles(
            universe=universe,
            fee_bps=fee_bps,
            min_edge_bps=min_edge_bps,
        )
    except Exception as e:
        log.warning("tri_scanner.detect_failed", error=str(e))
        return 0

    detected_n = len(triangles)
    if detected_n:
        # Granularity by venue: one +1 per venue with at least one cycle.
        venue_counts: dict[str, int] = {}
        for tri in triangles:
            venue_counts[tri.venue] = venue_counts.get(tri.venue, 0) + 1
        for venue, n in venue_counts.items():
            TRIANGLES_DETECTED_TOTAL.labels(venue=venue).inc(n)
    log.info(
        "tri_scanner.detect.done",
        venues=len(universe),
        symbols=sum(len(u.book) for u in universe),
        triangles=detected_n,
        fee_bps=fee_bps,
        min_edge_bps=min_edge_bps,
    )

    rm = _build_risk_manager()

    count = 0
    for tri in triangles[:MAX_PERSISTED_PER_SCAN]:
        verdict = _evaluate_triangle(rm, tri, min_edge_bps)
        if not verdict.approved:
            TRIANGLES_REJECTED_TOTAL.labels(
                venue=tri.venue, reason=_verdict_bucket(verdict.reason),
            ).inc()
            log.info(
                "tri_scanner.triangle.rejected",
                venue=tri.venue,
                edge_bps=tri.edge_bps,
                reason=verdict.reason,
            )
            continue
        await persist_and_publish(tri, redis_client)
        count += 1
    return count


def _verdict_bucket(reason: str) -> str:
    """Map a free-form RiskVerdict.reason to a low-cardinality label bucket."""
    r = reason.lower()
    if "drawdown" in r:
        return "drawdown"
    if "daily loss" in r:
        return "daily_loss"
    if "consecutive" in r:
        return "consecutive_losses"
    if "trades today" in r:
        return "trades_per_day"
    if "net apr" in r:
        return "low_edge"
    return "other"


async def run_loop(stream: _SnapshotSource, stop_after: int | None = 1) -> None:
    """Run the triangular scanner in a loop.

    Args:
        stream: the OrderbookStream-like object that owns live state.
        stop_after: if set, run exactly this many iterations. If None,
            loop forever (production daemon).
    """
    log.info(
        "tri_scanner.start",
        env=settings.APP_ENV,
        dry_run=settings.DRY_RUN,
        interval_s=settings.TRIANGULAR_INTERVAL_SECONDS,
    )
    iterations = 0
    interval = float(settings.TRIANGULAR_INTERVAL_SECONDS)
    while True:
        iterations += 1
        try:
            count = await scan_tri_once(stream)
            log.info(
                "tri_scanner.iteration.done",
                iteration=iterations, triangles_published=count,
            )
        except Exception as e:
            log.warning(
                "tri_scanner.iteration.error",
                iteration=iterations, error=str(e),
            )
        if stop_after is not None and iterations >= stop_after:
            break
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            log.info("tri_scanner.loop.cancelled", iteration=iterations)
            raise


__all__ = [
    "scan_tri_once",
    "run_loop",
    "triangle_to_publish_dict",
    "persist_and_publish",
    "_build_risk_manager",
    "_evaluate_triangle",
    "_universe_from_snapshot",
    "_verdict_bucket",
    "CHANNEL",
    "MAX_PERSISTED_PER_SCAN",
]
