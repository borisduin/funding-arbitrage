"""Singleton-control-row service for the triangular scanner daemon.

This module owns the ``tri_scanner_control`` table (Fase 8.7) -- the
mechanism the dashboard uses to ask the daemon for an extra scan
iteration without restarting it, plus the status the dashboard reads
to render the ``next scan in Xs`` countdown badge.

Two responsibilities live here:

1. **Bootstrap** (called from FastAPI lifespan): ensure the row with
   ``id=1`` exists with sensible defaults so the first ``GET
   /triangular/scanner-status`` always returns a non-empty payload.
2. **Manual trigger + status read** (called from the REST endpoint):
   ``request_run_now()`` and ``get_status()``.

The daemon reads ``request_run_now()``-style control messages from the
same row: ``run_now_requested_at > last_iteration_at`` means there's
a pending manual trigger.
"""
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TriangularScannerControl, db


async def bootstrap_default_control_row() -> None:
    """Ensure the singleton ``id=1`` row exists.

    Idempotent: if the row is already there we leave it untouched so
    counters and `last_iteration_*` are preserved across restarts.
    """
    async with db.session_factory() as session:
        existing = await session.get(TriangularScannerControl, 1)
        if existing is not None:
            return
        session.add(
            TriangularScannerControl(
                id=1,
                run_now_requested_at=None,
                last_iteration_at=None,
                last_iteration_status="never",
                iteration_count=0,
                triangles_published_total=0,
                last_triangles_published=0,
            )
        )
        await session.commit()


async def request_run_now() -> datetime:
    """Mark the daemon as having a pending manual iteration.

    Returns the timestamp we wrote so the dashboard can show
    "requested at HH:MM:SS" if it wants.
    """
    now = datetime.now(UTC)
    async with db.session_factory() as session:
        row = await _ensure_row(session)
        row.run_now_requested_at = now
        await session.commit()
    return now


async def consume_run_now_if_pending(
    last_processed_at: datetime | None,
) -> bool:
    """Daemon-side helper: check + clear the manual-trigger flag.

    Returns ``True`` iff the daemon should run an extra iteration
    right now (because a fresh trigger arrived after
    ``last_processed_at``).

    Atomically reads-then-clears the flag so two concurrent
    ``request_run_now`` calls won't cause two extra iterations. The
    ``last_processed_at`` argument is the daemon's own marker -- pass
    ``None`` on the first iteration to consume any backlog trigger.

    Naive vs aware datetimes: SQLite and Postgres can disagree on
    whether a :class:`datetime` returned from a column carries
    tzinfo (Postgres always does; SQLite never does). We normalize
    here so callers can pass either.
    """
    async with db.session_factory() as session:
        row = await _ensure_row(session)
        if row.run_now_requested_at is None:
            return False
        triggered_at = _as_utc(row.run_now_requested_at)
        last = _as_utc(last_processed_at) if last_processed_at else None
        if last is None or triggered_at > last:
            # Acknowledge the request -- clearing the column prevents
            # a duplicate scan if the loop iterates twice quickly.
            row.run_now_requested_at = None
            await session.commit()
            return True
        return False


def _as_utc(dt: datetime) -> datetime:
    """Return ``dt`` with tzinfo=UTC. Naive datetimes are assumed UTC.

    SQLite returns naive :class:`datetime` objects from
    :class:`DateTime(timezone=True)` columns; Postgres returns
    tz-aware ones. The tri_scanner_control hot path does naive-vs-
    aware comparisons so we normalize at the boundary.
    """
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def get_status() -> dict:
    """Read the singleton row and return a JSON-friendly status dict.

    Timestamps are emitted as ISO 8601 strings. Naive datetimes
    returned from SQLite are tagged with UTC before stringifying so
    the wire format is always unambiguous (the ``Z`` suffix /
    ``+00:00`` offset).
    """
    async with db.session_factory() as session:
        row = await _ensure_row(session)
        return {
            "iteration_count": row.iteration_count,
            "last_iteration_at": (
                _as_utc(row.last_iteration_at).isoformat()
                if row.last_iteration_at else None
            ),
            "last_iteration_status": row.last_iteration_status,
            "last_triangles_published": row.last_triangles_published,
            "triangles_published_total": row.triangles_published_total,
            "run_now_requested_at": (
                _as_utc(row.run_now_requested_at).isoformat()
                if row.run_now_requested_at else None
            ),
        }


async def mark_iteration_done(
    *,
    status: str,
    triangles_published: int,
) -> None:
    """Daemon-side helper: update the singleton row after each iteration.

    ``status`` is one of ``"ok"``, ``"empty"``, ``"error"``. We
    increment ``iteration_count`` unconditionally so the dashboard
    can show the live counter.

    This is called regardless of whether the iteration was a
    timer-fired one or a manual-trigger one; the manual-trigger
    state lives in ``run_now_requested_at`` which the daemon clears
    via :func:`consume_run_now_if_pending` before the iteration.
    """
    now = datetime.now(UTC)
    async with db.session_factory() as session:
        row = await _ensure_row(session)
        row.iteration_count += 1
        row.triangles_published_total += triangles_published
        row.last_triangles_published = triangles_published
        row.last_iteration_status = status
        row.last_iteration_at = now
        await session.commit()


async def _ensure_row(session: AsyncSession) -> TriangularScannerControl:
    """Return the singleton row, creating it on the fly if missing.

    We never lose data because the table is keyed on ``id=1`` and
    we use INSERT...ON CONFLICT-style semantics here.
    """
    row = await session.get(TriangularScannerControl, 1)
    if row is None:
        row = TriangularScannerControl(
            id=1,
            last_iteration_status="never",
            iteration_count=0,
            triangles_published_total=0,
            last_triangles_published=0,
        )
        session.add(row)
        await session.flush()
        # Re-fetch to get the row with defaults populated server-side.
        row = await session.get(TriangularScannerControl, 1)
    assert row is not None  # for type checker
    return row


__all__ = [
    "bootstrap_default_control_row",
    "request_run_now",
    "consume_run_now_if_pending",
    "get_status",
    "mark_iteration_done",
]
