"""
Triangular scanner run script (Fase 8.5).

The triangular scanner is fundamentally different from the funding-rate
scanner: it does NOT pull snapshots from the exchange on each tick. It
maintains a long-lived :class:`app.services.orderbook_stream.OrderbookStream`
that holds in-process L2 state across scans, and the detector reads that
state via ``stream.snapshot()``.

Lifecycle (this file):
    1. Load config (DRY_RUN=true default).
    2. Build the OrderbookStream (one task per venue) and start its
       ``run()`` background task. ccxt WS feed gives us the L2 top-of-book.
    3. Warmup: wait up to ``warmup_max_wait_s`` (default 30s) for the
       stream to report at least one venue with data. This avoids
       firing ``scan_tri_once`` against an empty universe and flooding
       log lines with 0-triangle empties.
    4. Scan loop: invoke ``scan_tri_once(stream)`` every
       ``settings.TRIANGULAR_INTERVAL_SECONDS`` (default 5s). Each
       scan pulls a snapshot, runs the detector, persists + publishes
       qualifying triangles to Postgres + Redis. Errors per iteration
       are logged but do not kill the loop.
    5. SIGTERM/SIGINT clean cancellation in --loop mode.

This script never places orders. The :class:`TriangularExecutor` does
NOT run here -- that requires Boris explicit confirmation after the
24h DRY_RUN observation (Fase 8.5 close + review).

USAGE (mirrors run_scanner.py):
    python -m scripts.run_tri_scanner                  # one iteration
    python -m scripts.run_tri_scanner --loop           # loop forever
    TRI_SCANNER_LOOP=true python -m scripts.run_tri_scanner
    docker compose -f docker-compose.dev.yml run --rm tri-scanner
    docker compose -f docker-compose.dev.yml run --rm tri-scanner --loop
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
from datetime import datetime, UTC
from typing import Any, Protocol

from app.core.config import settings
from app.services.orderbook_stream import OrderbookStream
from app.services.run_tri_scanner import auto_execute_pending
from app.services.tri_scanner import scan_tri_once
from app.utils.logger import configure_logging, get_logger
from app.models import db

log = get_logger("scanner")


# ---------------------------------------------------------------------------
# Configurable defaults
# ---------------------------------------------------------------------------

# Default warmup ceiling. Trades off startup latency vs false-empty scans.
# If the WS feeds are slow to first frame (Binance cold start can take 5-10s
# in our tests), we still want to converge to "empty scan" instead of hanging.
DEFAULT_WARMUP_MAX_WAIT_S = 30.0

# Polling interval (seconds) for the warmup loop. Short value -> fast reaction
# when data arrives, but more CPU. 0.1s is a good compromise.
WARMUP_POLL_INTERVAL_S = 0.5


# ---------------------------------------------------------------------------
# Protocol so the scanner loop accepts any object exposing snapshot().
# ---------------------------------------------------------------------------


class _SnapshotSource(Protocol):
    def snapshot(self) -> dict[str, dict[str, tuple[Any, Any]]]: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def build_orderbook_stream(
    venues: list[str] | None = None,
    symbols_per_venue: dict[str, list[str]] | None = None,
    reconnect_sec: float | None = None,
) -> OrderbookStream:
    """Construct the long-lived OrderbookStream used by the triangular loop.

    Args:
        venues: ccxt ids to subscribe to. Defaults to ``["binanceusdm", "bybit"]``;
            the funding-rate scanner runs against the derivatives venue
            (binanceusdm) plus bybit spot, which is where ccxt.pro
            ``watchOrderBookForSymbols`` works reliably with the spot
            format in 4.4.50.
        symbols_per_venue: per-venue symbol list. Defaults to the
            USDT-cycle-compatible triplet ``[BTC/USDT, ETH/BTC, ETH/USDT]``
            on every venue.
        reconnect_sec: override the per-venue reconnect backoff. Tests
            typically leave this at default.

    As of Fase 8.7, ``:func:`main``` reads
    ``TRIANGULAR_SYMBOLS_PER_VENUE`` from the DB and passes the result
    here explicitly -- this helper no longer touches the DB itself, so
    it stays sync and trivially unit-testable.
    """
    if venues is None:
        venues = ["binanceusdm", "bybit"]
    if symbols_per_venue is None:
        default_symbols = ["BTC/USDT", "ETH/BTC", "ETH/USDT"]
        symbols_per_venue = {v: list(default_symbols) for v in venues}
    return OrderbookStream(
        venues=venues,
        symbols_per_venue=symbols_per_venue,
        reconnect_sec=reconnect_sec or 5.0,
    )


async def _drive_stream(stream: OrderbookStream) -> None:
    """Run the OrderbookStream's reconnect loop forever in the background.

    Cancellation propagates: when the parent task is cancelled (SIGTERM),
    this coroutine receives CancelledError and exits cleanly.
    """
    try:
        await stream.run()
    except asyncio.CancelledError:
        # Close any open ccxt clients before propagating.
        for venue, client in list(stream._clients.items()):  # noqa: SLF001
            try:
                await client.close()
            except Exception as e:  # pragma: no cover - best-effort cleanup
                log.warning("tri_scanner.stream_close_error", venue=venue, error=str(e))
        raise


async def warmup_stream(
    stream: _SnapshotSource,
    max_wait_s: float = DEFAULT_WARMUP_MAX_WAIT_S,
) -> None:
    """Wait until the OrderbookStream has at least one venue with one symbol.

    Returns immediately if data is already present, OR after ``max_wait_s``
    elapsed (whichever comes first). The latter matters: when ccxt WS
    feeds are temporarily down (common during weekend maintenance), we
    don't want the daemon to hang on startup forever.
    """
    deadline = asyncio.get_running_loop().time() + max_wait_s
    while True:
        snap = stream.snapshot()
        if any(symbols for symbols in snap.values()):
            log.info(
                "tri_scanner.warmup.ready",
                venues=list(snap.keys()),
                symbols=sum(len(s) for s in snap.values()),
            )
            return
        if asyncio.get_running_loop().time() >= deadline:
            log.warning(
                "tri_scanner.warmup.timeout",
                max_wait_s=max_wait_s,
                note="starting scan loop with empty stream; iterations will be no-ops until data arrives",
            )
            return
        await asyncio.sleep(WARMUP_POLL_INTERVAL_S)


# ---------------------------------------------------------------------------
# CLI parsing (mirrors run_scanner._parse_args)
# ---------------------------------------------------------------------------


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Triangular arbitrage scanner")
    parser.add_argument(
        "--loop",
        action="store_true",
        default=os.environ.get("TRI_SCANNER_LOOP", "").lower() in ("1", "true", "yes"),
        help="Loop forever (production daemon). Default: one iteration only.",
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def main(max_iterations: int | None = None) -> None:
    """Production entry point.

    Args:
        max_iterations: TEST-ONLY cap on iteration count. None in
            production. When set, the loop exits after N iterations,
            which is the only way to drive the daemon to termination
            in unit tests without depending on a real SIGTERM delivery.
    """
    configure_logging()
    args = _parse_args()
    stop_after: int | None = None if args.loop else 1

    # Read TRIANGULAR_INTERVAL_SECONDS from the DB-backed SettingsService so
    # the value is consistent with what the endpoint serves
    # (``/triangular/scanner-status``). Fall back to the pydantic env on
    # cold start or DB blip.
    from app.services.settings_service import SettingsService
    interval_seconds_db: int | None = None
    try:
        async with db.session_factory() as session:
            svc = SettingsService()
            interval_seconds_db = await svc.get_int_cached(
                session, "TRIANGULAR_INTERVAL_SECONDS",
                default=int(settings.TRIANGULAR_INTERVAL_SECONDS),
            )
    except Exception:
        interval_seconds_db = None
    effective_interval = (
        interval_seconds_db
        if interval_seconds_db is not None
        else int(settings.TRIANGULAR_INTERVAL_SECONDS)
    )

    log.info(
        "tri_scanner.cli.start",
        env=settings.APP_ENV,
        dry_run=settings.DRY_RUN,
        loop=args.loop,
        interval_s=effective_interval,
        interval_source="db" if interval_seconds_db is not None else "env",
    )

    # Load the TRIANGULAR_SYMBOLS_PER_VENUE row from the DB BEFORE we
    # construct the OrderbookStream. Doing it here (inside main, which
    # already owns an event loop) avoids the asyncio.run() nested-loop
    # crash we'd hit if we tried to load it inside the sync
    # ``build_orderbook_stream``.
    symbols_per_venue: dict[str, list[str]] = {}
    default_venues = ["binanceusdm", "bybit"]
    try:
        from app.services.settings_service import SettingsService
        async with db.session_factory() as session:
            svc = SettingsService()
            raw = await svc.get_json_cached(
                session,
                "TRIANGULAR_SYMBOLS_PER_VENUE",
                default={},
            )
        if isinstance(raw, dict):
            symbols_per_venue = {
                str(k): [str(s) for s in v if isinstance(s, str)]
                for k, v in raw.items()
                if isinstance(v, list)
            }
    except Exception as e:  # pragma: no cover - best-effort
        log.warning(
            "tri_scanner.symbols_load_failed",
            error=str(e),
            note="falling back to BTC/ETH/USDT default",
        )

    stream = build_orderbook_stream(
        venues=default_venues,
        symbols_per_venue=symbols_per_venue or None,  # None → default triplet
    )
    stream_task = asyncio.create_task(_drive_stream(stream), name="tri-orderbook-stream")
    log.info(
        "tri_scanner.stream.task_spawned",
        task=stream_task.get_name(),
        venues=default_venues,
        symbols_per_venue_size={k: len(v) for k, v in (symbols_per_venue or {}).items()} or "default",
    )

    try:
        await warmup_stream(stream)
        await _run_loop(
            stream,
            stop_after=stop_after,
            max_iterations=max_iterations,
            interval_seconds_db=interval_seconds_db,
        )
    finally:
        log.info("tri_scanner.stream.cancelling", task=stream_task.get_name())
        stream_task.cancel()
        try:
            await stream_task
        except asyncio.CancelledError:
            pass
        log.info("tri_scanner.stream.cancelled", task=stream_task.get_name())


async def _run_loop(
    stream: _SnapshotSource,
    stop_after: int | None = 1,
    max_iterations: int | None = None,
    interval_seconds_db: int | None = None,
) -> None:
    """Iterative scan loop. Mirrors app.services.scanner.run_loop.

    In --loop mode, installs SIGTERM/SIGINT handlers so Docker stop /
    Ctrl-C cleanly cancel the loop. Per-iteration exceptions are logged
    and never propagate (the daemon must survive transient ccxt errors).

    Fase 8.7 manual Run-Now: after every iteration we poll the
    ``tri_scanner_control`` singleton row for a fresh
    ``run_now_requested_at`` timestamp. When found, we run another
    iteration *immediately* (no sleep). This keeps the dashboard's
    "Run now" button responsive without burning the configured
    ``interval`` budget. The flag is cleared atomically inside
    ``consume_run_now_if_pending``.

    ``max_iterations`` is a TEST-ONLY knob (None in production). It caps
    the total number of iterations so unit tests do not need to await a
    signal handler firing - they observe the loop body's effect N times.
    """
    from app.services.tri_scanner_control import (
        consume_run_now_if_pending,
        mark_iteration_done,
    )

    if stop_after is None and max_iterations is None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, loop.stop)
            except NotImplementedError:
                # Windows / non-Unix: signal handlers may not be available.
                # We still tolerate; the daemon exits when the process is
                # killed.
                pass
        log.info("tri_scanner.loop.daemon_mode", interval_s=settings.TRIANGULAR_INTERVAL_SECONDS)

    iterations = 0
    last_iteration_at: datetime | None = None
    interval = float(
        interval_seconds_db
        if interval_seconds_db is not None
        else int(settings.TRIANGULAR_INTERVAL_SECONDS)
    )
    while True:
        iterations += 1
        iteration_status = "empty"
        triangles_count = 0
        try:
            triangles_count = await scan_tri_once(stream)
            iteration_status = "ok" if triangles_count > 0 else "empty"
            log.info(
                "tri_scanner.iteration.done",
                iteration=iterations, triangles_published=triangles_count,
            )
            # Fase 9.4: optional auto-execute after each scan.
            # Gated by DRY_RUN=false AND TRIANGULAR_AUTO_EXECUTE=true.
            # No-op in DRY_RUN (paper) or manual (default) modes.
            await auto_execute_pending()
        except Exception as e:
            iteration_status = "error"
            log.warning(
                "tri_scanner.iteration.error",
                iteration=iterations,
                error=str(e),
            )
        # Update the control row once per iteration, even if the
        # iteration produced zero cycles -- the dashboard's "iter #N"
        # badge updates live.
        try:
            await mark_iteration_done(
                status=iteration_status,
                triangles_published=triangles_count,
            )
            last_iteration_at = datetime.now(UTC)
        except Exception as e:
            log.warning(
                "tri_scanner.control_update_failed",
                iteration=iterations,
                error=str(e),
            )

        # Exit BEFORE the next sleep so the loop terminates ASAP when
        # stop_after or max_iterations is hit.
        if stop_after is not None and iterations >= stop_after:
            break
        if max_iterations is not None and iterations >= max_iterations:
            break

        # Honor a pending manual Run-Now: when the dashboard hits the
        # button, the dashboard-side endpoint raises
        # ``run_now_requested_at`` on the same control row. We consume
        # it here and immediately run another iteration. We yield to
        # the event loop periodically (max 200ms) so a SIGTERM is
        # processed within ~quarter-second even when the dashboard
        # is spamming Run-Now.
        manual_fired = await consume_run_now_if_pending(
            last_processed_at=last_iteration_at,
        )
        if manual_fired:
            log.info(
                "tri_scanner.run_now.consumed",
                iteration=iterations,
            )
            continue
        await asyncio.sleep(interval)
        if stop_after is None and max_iterations is None and not asyncio.get_running_loop().is_running():
            log.info("tri_scanner.loop.stopped", iteration=iterations)
            break


__all__ = ["main", "_parse_args", "build_orderbook_stream", "warmup_stream"]


if __name__ == "__main__":
    """CLI entry point. Run via:

        python -m scripts.run_tri_scanner           # one iteration
        python -m scripts.run_tri_scanner --loop    # daemon mode (forever)
    """
    asyncio.run(main())
