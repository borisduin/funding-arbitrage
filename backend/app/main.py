"""
FastAPI application factory + lifespan.

Why a factory pattern?
    - Enables `app = create_app()` for test isolation (each test gets a fresh app).
    - Cleanly separates startup/shutdown logic from request handling.
    - Avoids global side effects at import time.

Lifespan handles:
    - DB engine creation + disposal.
    - Redis connection pool creation + disposal.
    - Logger configuration.

Run locally:
    cd backend && uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from decimal import Decimal

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.websocket import redis_subscriber_loop
from app.core.config import settings


def _configure_logging() -> None:
    """Configure structlog to emit JSON in production, console in dev."""
    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
    ]
    if settings.is_production:
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer(colors=True))

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.LOG_LEVEL)
        ),
        cache_logger_on_first_use=True,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown hooks."""
    _configure_logging()
    log = structlog.get_logger()
    log.info(
        "funding_arbitrage.startup",
        env=settings.APP_ENV,
        dry_run=settings.DRY_RUN,
        exchanges=settings.exchange_list,
    )

    # ---- Bootstrap configurable settings (Fase 8.7) ----
    # Idempotent: only inserts missing canonical rows. Done here so the
    # first user-facing request never hits a "key not found" 404.
    from app.api.settings import _service as settings_service  # noqa: PLC0415
    from app.models import db  # noqa: PLC0415

    try:
        async with db.session_factory() as session:
            inserted = await settings_service().bootstrap_defaults(session)
            await session.commit()
            if inserted:
                log.info("settings.bootstrap", inserted=inserted)
    except Exception as exc:  # pragma: no cover -- bootstrap is best-effort
        log.warning("settings.bootstrap_failed", error=str(exc))

    # ---- Bootstrap the tri_scanner_control singleton row ----
    # The dashboard reads this row on every page load to render the
    # "next scan in Xs" badge. We seed it here so the row exists even
    # if the daemon is not running yet.
    try:
        from app.services.tri_scanner_control import (
            bootstrap_default_control_row,
        )  # noqa: PLC0415
        await bootstrap_default_control_row()
        log.info("tri_scanner_control.bootstrap")
    except Exception as exc:  # pragma: no cover -- bootstrap is best-effort
        log.warning("tri_scanner_control.bootstrap_failed", error=str(exc))

    # ---- Bootstrap the live RiskManager singleton (Fase 8.6.C) ----
    # If the risk_state row exists, restore the persisted equity /
    # daily counters into the in-process RiskManager. Otherwise
    # seed it with the project defaults.
    try:
        from datetime import date as _date

        from app.risk.risk_manager import (
            DailyRiskState,
            EquityState,
            RiskManager,
        )
        from app.services.risk_state_repository import (
            RiskState,
            RiskStateRepository,
        )
        repo = RiskStateRepository()
        persisted = await repo.load()
        if persisted is None:
            initial = RiskState(
                current_equity=Decimal("10000"),
                peak_equity=Decimal("10000"),
                pnl_pct_today=Decimal("0"),
                trades_today=0,
                entries_this_funding_interval=0,
                consecutive_losses=0,
                last_funding_interval_at=None,
                today=_date.today(),
            )
            await repo.create(initial)
            persisted = initial
            log.info("risk_state.bootstrap", equity=str(initial.current_equity))
        live = RiskManager(
            equity=EquityState(
                current_equity=persisted.current_equity,
                peak_equity=persisted.peak_equity,
            ),
            daily=DailyRiskState(
                date=persisted.today,
                pnl_pct_today=persisted.pnl_pct_today,
                trades_today=persisted.trades_today,
                entries_this_funding_interval=persisted.entries_this_funding_interval,
                consecutive_losses=persisted.consecutive_losses,
                last_funding_interval_at=persisted.last_funding_interval_at,
            ),
        )
        app.state.risk_manager = live
        app.state.risk_state_repo = repo
        log.info("risk_manager.bootstrap",
                 equity=str(persisted.current_equity),
                 peak=str(persisted.peak_equity),
                 version=persisted.version)
    except Exception as exc:  # pragma: no cover -- bootstrap is best-effort
        log.warning("risk_manager.bootstrap_failed", error=str(exc))

    # ---- Initialize infrastructure clients (lazy: just store config, init on first use) ----
    # We deliberately do NOT connect to PostgreSQL or Redis here.
    # Reason: the app can boot even if those services are temporarily down
    # (FastAPI will return 503 from health checks until they recover).
    # This keeps `docker compose up backend` from blocking on infra startup.

    # ---- Background tasks: one Redis subscriber per WS channel (Fase 8.7) ----
    # The scanners publish to two Redis channels:
    #   "opportunities:new"        - cross-exchange funding
    #   "tri_opportunities:new"    - same-exchange triangular
    # Each subscriber pushes messages into its own ConnectionManager so
    # funding messages never bleed into triangular clients and vice versa.
    from app.api.websocket import (  # noqa: PLC0415 (import-time cycle avoidance)
        CHANNEL,
        TRI_CHANNEL,
    )
    sub_tasks = [
        asyncio.create_task(
            redis_subscriber_loop(CHANNEL),
            name="ws-subscriber-funding",
        ),
        asyncio.create_task(
            redis_subscriber_loop(TRI_CHANNEL),
            name="ws-subscriber-triangular",
        ),
    ]
    for t in sub_tasks:
        log.info("ws.subscriber.task_spawned", task=t.get_name())

    # ---- Funding-bot orchestrator (Fase 8.8) ----
    # Two long-lived tasks share the RiskManager singleton and the DB
    # connection pool. The scan+execute loop picks up opportunities the
    # scanner writes as ``status='new'`` and routes them through the risk gate.
    # The monitor loop evaluates OPEN positions against the BrokeBot exit
    # rules every POSITION_MONITOR_INTERVAL_SECONDS. Both are gated by
    # settings so prod can disable the auto-trade path while keeping the
    # detection path running.
    if settings.BOT_ENABLED and getattr(app.state, "risk_manager", None) is not None:
        from app.services.funding_bot import bot_loop, monitor_loop
        sub_tasks.append(asyncio.create_task(
            bot_loop(
                app.state.risk_manager,
                scan_interval_s=float(settings.SCANNER_INTERVAL_SECONDS),
                state_repo=getattr(app.state, "risk_state_repo", None),
            ),
            name="funding-bot",
        ))
        log.info(
            "funding_bot.spawned",
            task="funding-bot",
            scan_interval_s=settings.SCANNER_INTERVAL_SECONDS,
            dry_run=settings.DRY_RUN,
            max_new=settings.BOT_MAX_NEW_PER_TICK,
        )
        if settings.POSITION_MONITOR_ENABLED:
            sub_tasks.append(asyncio.create_task(
                monitor_loop(
                    monitor_interval_s=float(settings.POSITION_MONITOR_INTERVAL_SECONDS),
                    risk_manager=app.state.risk_manager,
                    state_repo=getattr(app.state, "risk_state_repo", None),
                ),
                name="position-monitor",
            ))
            log.info(
                "position_monitor.spawned",
                task="position-monitor",
                monitor_interval_s=settings.POSITION_MONITOR_INTERVAL_SECONDS,
            )

        # Exchange reconciler (Fase 8.9 subphase 10). Always spawn in
        # DRY_RUN=False -- reconcile_loop is a no-op in DRY_RUN so it
        # is safe to leave running. Settings toggles: RECONCILER_ENABLED,
        # RECONCILER_INTERVAL_SECONDS (hot-reloaded by the loop itself).
        from app.models import db as _db
        from app.services.exchange_reconciler import reconcile_loop as _recon_loop
        from app.services.settings_service import SettingsService
        async with _db.session_factory() as _sess:
            recon_settings = SettingsService()
            enabled = await recon_settings.get_bool(_sess, "RECONCILER_ENABLED", default=True)
            interval = await recon_settings.get_int(_sess, "RECONCILER_INTERVAL_SECONDS", default=30)
        if enabled:
            sub_tasks.append(asyncio.create_task(
                _recon_loop(interval_s=float(interval)),
                name="exchange-reconciler",
            ))
            log.info(
                "exchange_reconciler.spawned",
                task="exchange-reconciler",
                interval_s=interval,
            )

    try:
        yield
    finally:
        for t in sub_tasks:
            log.info("ws.subscriber.cancelling", task=t.get_name())
            t.cancel()
        for t in sub_tasks:
            with suppress(asyncio.CancelledError):
                await t
            log.info("ws.subscriber.cancelled", task=t.get_name())

    log.info("funding_arbitrage.shutdown")


def create_app() -> FastAPI:
    """Application factory. Use `app = create_app()` everywhere; don't import a module-level app."""
    app = FastAPI(
        title="Funding Arbitrage API",
        description=(
            "Crypto funding-rate arbitrage tool. CryptoFundingArb (hamood1337) core + "
            "BrokeBot risk manager + rustjesty Hyperliquid connector + BrokeBot JSONL audit log. "
            "See README.md for the full architecture."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )

    # ---- CORS ----
    # Frontend will hit us from Vite (5173) or production behind nginx.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---- Prometheus HTTP metrics middleware (Fase 6.2) ----
    # Must be added before routes are included, so all requests (including
    # 404s from /metrics itself) get instrumented.
    from app.api.metrics_middleware import PrometheusHTTPMiddleware
    app.add_middleware(PrometheusHTTPMiddleware)

    # ---- Health check (used by docker-compose healthcheck + load balancers) ----
    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "env": settings.APP_ENV,
            "dry_run": str(settings.DRY_RUN),
            "version": "0.1.0",
        }

    @app.get("/exchanges", tags=["ops"])
    async def exchanges() -> dict[str, list[str]]:
        """List enabled exchanges. Static for now; will be queried from DB later."""
        return {"enabled": settings.exchange_list}

    # ---- Routes (Fase 1 wired) ----
    from app.api.backtest import router as backtest_router
    from app.api.mark_prices import router as mark_prices_router
    from app.api.metrics import router as metrics_router
    from app.api.opportunities import router as opportunities_router
    from app.api.orders import router as orders_router
    from app.api.positions import router as positions_router
    from app.api.triangular import router as triangular_router
    from app.api.websocket import router as ws_router

    app.include_router(opportunities_router, prefix="/opportunities", tags=["scanner"])
    app.include_router(mark_prices_router, tags=["mark-prices"])
    app.include_router(orders_router, prefix="/orders", tags=["execution"])
    app.include_router(positions_router, prefix="/positions", tags=["execution"])
    # Triangular dashboard endpoints (Fase 8.4). Mounted at root because
    # the routes already include the prefix (``/triangular-opportunities``
    # etc.) to keep the WS path symmetric.
    app.include_router(triangular_router, tags=["triangular"])
    app.include_router(backtest_router, tags=["backtest"])
    app.include_router(ws_router, prefix="/ws", tags=["streaming"])
    # Prometheus scrape endpoint (Fase 6.2). Mounted at root, no prefix,
    # because that's the convention every Prometheus expects.
    app.include_router(metrics_router, tags=["ops"])
    # Settings CRUD (Fase 8.7 -- configurable settings in DB).
    from app.api.settings import router as settings_router  # noqa: E402
    app.include_router(settings_router, prefix="/settings", tags=["settings"])
    # Runtime bot control (Fase 8.8 -- /bot/{pause,resume,status} + /positions/{id}/close).
    from app.api.bot import router as bot_router  # noqa: E402
    app.include_router(bot_router, tags=["control"])

    return app


# Module-level app for uvicorn (`uvicorn app.main:app`).
app = create_app()


if __name__ == "__main__":
    # Convenience: `python -m app.main` to run dev server.
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.API_HOST,
        port=settings.API_PORT,
        reload=not settings.is_production,
        log_level=settings.LOG_LEVEL.lower(),
    )
    sys.exit(0)

