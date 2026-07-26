"""Funding-rate delta-neutral orchestrator (Fase 8.8).

Why a separate module?
    The scanner detects opportunities and persists them with ``status='new'``.
    The RiskManager gates each entry. The ExecutionService builds the paper
    position + orders. Until now nothing wired those three together inside the
    backend -- ``/orders/execute`` required manual ``"CONFIRM"`` from the
    operator. This module is the bridge: it picks up NEW rows, runs the risk
    gate, and on approve delegates to the execution service.

Why a hot loop in the lifespan (not a separate daemon)?
    - The RiskManager singleton lives in ``app.state.risk_manager``. A separate
      daemon would need its own copy and drift from the API path immediately.
    - DRY_RUN execution is sub-second and consumes no exchange rate budget, so
      running it next to uvicorn is cheap.
    - Single process, single source of truth for ``risk_state``.

Lifecycle:
    - Started in ``main.py`` ``lifespan`` as two ``asyncio.create_task``s:
      one for the scan+execute loop, one for the position monitor loop.
    - Each loop respects ``asyncio.CancelledError`` so SIGTERM exits cleanly.
    - Loops are gated by settings (``BOT_ENABLED``, ``POSITION_MONITOR_ENABLED``)
      so prod can disable the auto-trade path while keeping the detection path.

NON-NEGOTIABLE rules (BrokeBot port):
    R1. DRY_RUN default true. Live mode requires Boris explicit confirmation.
    R2. Position sizing: risk 1% of equity per trade.
    R3-R9. Enforced inside ``RiskManager.evaluate_entry`` and
    ``ExecutionService.place_delta_neutral`` (paper FILLED path).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC
from decimal import Decimal

import structlog
from sqlalchemy import select

from app.core.config import settings
from app.models import Opportunity, OpportunityStatus, db
from app.risk.risk_manager import RiskManager
from app.services.execution import ExecutionService
from app.services.risk_state_repository import RiskStateRepository
from app.services.settings_service import SettingsService

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExecuteResult:
    """Outcome of one ``execute_pending_opportunities`` call.

    ``skipped_non_new`` is the count of NEW rows that exceeded the
    ``max_new`` cap (the newest N were executed; the older ``N+k`` were
    left for a future tick). Rows with ``status != 'new'`` are filtered
    out by the WHERE clause and never appear here.
    """

    executed: int = 0
    risk_rejected: int = 0
    skipped_max_new: int = 0


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def execute_pending_opportunities(
    risk_manager: RiskManager,
    *,
    max_new: int = 10,
    quantity: Decimal = Decimal("1"),
    state_repo: RiskStateRepository | None = None,
) -> ExecuteResult:
    """Pick up ``Opportunity.status='new'`` rows and execute them through the risk gate.

    Args:
        risk_manager: the live in-process singleton (same instance the lifespan
            bootstraps into ``app.state.risk_manager``). State updates from
            previous trades are visible here.
        max_new: hard cap per call. Mirrors the defensive
            ``MAX_PERSISTED_PER_SCAN`` on the scanner side and keeps one tick
            from firing dozens of orders if the scanner backfills.
        quantity: paper quantity per leg (units of the asset). In DRY_RUN this
            is a placeholder; the live sizing uses
            ``risk_manager.evaluate_entry(...).suggested_size_usd``.
        state_repo: optional ``RiskStateRepository`` instance. When provided,
            every successful open is persisted to the ``risk_state`` row so
            that R5/R8 counters survive a backend restart. The lifespan wires
            the same singleton repo it bootstraps.

    Returns:
        :class:`ExecuteResult` with the per-tick counters. Caller (the bot
        loop) decides how often to invoke this and what to do with rejected
        opportunities (currently: leave them as ``new`` for the next tick).

    Notes:
        - The risk verdict is the source of truth for approve/reject. We do
          NOT touch ``opportunity.status`` until we get an approved verdict
          AND a successful ``place_delta_neutral`` call.
        - DRY_RUN-only path: orders are marked ``FILLED`` immediately and the
          Position is opened at the supplied entry prices. The position
          monitor will close them via the reconciler on the next funding
          cycle (or earlier on the stop/TP trigger).
    """
    result = ExecuteResult()

    async with db.session_factory() as session:
        # Pull the newest NEW opportunities first. The ``ix_opp_status_created``
        # index keeps this cheap even when thousands of historical rows are in
        # ``executed`` / ``expired``.
        rows = (
            await session.execute(
                select(Opportunity)
                .where(Opportunity.status == OpportunityStatus.NEW)
                .order_by(Opportunity.created_at.desc())
                .limit(max_new)
            )
        ).scalars().all()

        if not rows:
            return result

        # We need to count NEW vs other statuses among the rows that WERE in
        # the table but did not fit the limit (skipped due to max_new cap).
        # Easier: count the OVERFLOW directly via a separate query.
        overflow = (
            await session.execute(
                select(Opportunity.id)
                .where(Opportunity.status == OpportunityStatus.NEW)
                .order_by(Opportunity.created_at.desc())
                .offset(max_new)
            )
        ).all()
        result = ExecuteResult(skipped_max_new=len(overflow))

    service = ExecutionService()

    executed = 0
    rejected = 0

    for opp in rows:
        # Risk gate first -- do NOT touch the DB on a reject.
        verdict = risk_manager.evaluate_entry(
            opportunity_net_apr_pct=opp.net_apr_pct,
            opportunity_asset=opp.asset,
            atr_15m=None,
            entry_price=None,
        )
        if not verdict.approved:
            log.info(
                "funding_bot.risk.rejected",
                opportunity_id=opp.id,
                asset=opp.asset,
                reason=verdict.reason,
            )
            rejected += 1
            continue

        # Sizing: the risk verdict carries a suggested_size_usd (1% of
        # equity per BrokeBot default). In DRY_RUN we still pass
        # ``Decimal('1')`` as the synthetic mark; in LIVE the loop caller
        # passes a real mark via the ``settings.LIVE_MARK_PRICE_OVERRIDE``
        # hot-reload or the live provider. The position monitor later
        # reconciles against the real mark price.
        suggested_size = verdict.suggested_size_usd or Decimal("100")
        placement = await service.place_delta_neutral(
            opportunity_id=opp.id,
            quantity=suggested_size / quantity if quantity > 0 else suggested_size,
            entry_price_long=quantity,
            entry_price_short=quantity,
            client_tag=f"bot-{uuid.uuid4().hex[:12]}",
        )
        if placement.success:
            # R8 / R5 enforcement: increment the in-process counters and
            # mirror them to the persisted risk_state row. Without this call
            # the bot could fire MAX_TRADES_PER_DAY * 2 trades per session
            # and a restart would re-arm the limit.
            risk_manager.record_trade_open()
            from app.services.alerts import trade_opened
            await trade_opened(
                opportunity_id=opp.id,
                asset=opp.asset,
                position_id=placement.position_id,
            )
            if state_repo is not None:
                try:
                    state = await state_repo.load()
                    if state is not None:
                        from dataclasses import replace as _replace
                        await state_repo.update(_replace(
                            state,
                            trades_today=risk_manager.daily.trades_today,
                            entries_this_funding_interval=risk_manager.daily.entries_this_funding_interval,
                            consecutive_losses=risk_manager.daily.consecutive_losses,
                            pnl_pct_today=risk_manager.daily.pnl_pct_today,
                        ))
                except Exception as exc:  # pragma: no cover -- defensive
                    log.warning("funding_bot.risk_state.persist_failed", error=str(exc))
            log.info(
                "funding_bot.executed",
                opportunity_id=opp.id,
                asset=opp.asset,
                position_id=placement.position_id,
            )
            executed += 1
        else:
            log.warning(
                "funding_bot.execution.failed",
                opportunity_id=opp.id,
                asset=opp.asset,
                error=placement.error,
            )

    return ExecuteResult(
        executed=executed,
        risk_rejected=rejected,
        skipped_max_new=result.skipped_max_new,
    )


# ---------------------------------------------------------------------------
# Bot loop (lifespan task)
# ---------------------------------------------------------------------------


async def bot_loop(
    risk_manager: RiskManager,
    *,
    scan_interval_s: float,
    state_repo: RiskStateRepository | None = None,
) -> None:
    """Scan forever, execute the NEW survivors, sleep, repeat.

    Each tick:
        1. ``scan_once()`` -- detect and persist cross-exchange opportunities.
        2. ``execute_pending_opportunities(risk_manager)`` -- paper-trade them
           through the risk gate.
        3. Sleep ``scan_interval_s`` (default: ``settings.SCANNER_INTERVAL_SECONDS``).

    Args:
        risk_manager: the live singleton. Same instance the lifespan
            bootstraps; passed in explicitly so tests can inject a mock.
        scan_interval_s: seconds between ticks. Defaults from settings in the
            lifespan wrapper, not here, to keep the loop testable.
        state_repo: optional ``RiskStateRepository`` instance. When provided,
            the orchestrator persists R5/R8 counters on every open so the
            in-memory RiskManager stays in sync with the ``risk_state`` row.

    Loop exits cleanly on ``asyncio.CancelledError`` (SIGTERM).
    """
    log.info(
        "funding_bot.start",
        dry_run=settings.DRY_RUN,
        scan_interval_s=scan_interval_s,
    )
    iteration = 0
    # Imported here to avoid the scanner module pulling ccxt at lifespan
    # boot -- ccxt is heavy and we want uvicorn to come up even if the
    # funding-rate scanner is disabled.
    from app.services.scanner import scan_once

    while True:
        iteration += 1
        try:
            # Respect the runtime pause flag set by /bot/pause. The
            # monitor still runs (so the operator can close manual
            # positions); only the open-new-trades path is paused.
            from app.main import app as _app
            if getattr(_app.state, "bot_paused", False):
                log.info(
                    "funding_bot.tick.skipped",
                    iteration=iteration,
                    reason="bot_paused",
                )
            else:
                # Reset R5 counter on every funding settle so MAX_ENTRIES_PER_FUNDING
                # actually enforces. Without this the counter accumulates
                # forever and the bot stops firing after one interval.
                await _maybe_reset_funding_interval(risk_manager, state_repo)

                scanned = await scan_once()
                outcome = await execute_pending_opportunities(
                    risk_manager, max_new=10, state_repo=state_repo,
                )
                log.info(
                    "funding_bot.tick",
                    iteration=iteration,
                    opportunities_persisted=scanned,
                    executed=outcome.executed,
                    risk_rejected=outcome.risk_rejected,
                    skipped_max_new=outcome.skipped_max_new,
                )
        except Exception as exc:  # pragma: no cover -- defensive
            log.warning(
                "funding_bot.tick.failed",
                iteration=iteration,
                error=str(exc),
            )
        try:
            await asyncio.sleep(scan_interval_s)
        except asyncio.CancelledError:
            log.info("funding_bot.cancelled", iteration=iteration)
            raise


async def monitor_loop(
    *,
    monitor_interval_s: float,
    risk_manager: RiskManager,
    state_repo: RiskStateRepository | None = None,
) -> None:
    """Position monitor loop.

    Each tick:
        1. Pull all OPEN positions from the DB.
        2. Evaluate each against the five BrokeBot exit rules.
        3. On a close decision, delegate to ``Reconciler.close_position``.

    Args:
        monitor_interval_s: seconds between ticks. Settings-driven in the
            lifespan wrapper.
        risk_manager: the live singleton.
        state_repo: optional ``RiskStateRepository`` instance.

    Loop exits cleanly on ``asyncio.CancelledError`` (SIGTERM).
    """
    log.info("position_monitor.start", monitor_interval_s=monitor_interval_s)
    iteration = 0
    # Imports kept here so the lifespan boot path stays lightweight.
    from sqlalchemy import select as _select

    from app.models import Opportunity as _Opp
    from app.models import Position as _Position
    from app.services.position_monitor import (
        MonitorConfig,
        _load_open_positions,
        evaluate_position,
    )
    from app.services.reconciler import Reconciler

    settings_svc = SettingsService()
    persist_tick_counter = 0

    async def _load_opp_by_id(opp_id):
        async with db.session_factory() as session:
            return (await session.execute(
                _select(_Opp).where(_Opp.id == opp_id)
            )).scalar_one_or_none()

    while True:
        iteration += 1
        try:
            # Hot-reload all knobs from app_settings every tick.
            async with db.session_factory() as _sess:
                config = MonitorConfig(
                    max_hold_hours=await settings_svc.get_float_cached(
                        _sess, "MONITOR_MAX_HOLD_HOURS", default=168.0,
                    ),
                    spread_normalised_ratio=await settings_svc.get_float_cached(
                        _sess, "MONITOR_SPREAD_NORMALISED_RATIO", default=0.5,
                    ),
                    atr_sl_multiplier=await settings_svc.get_float_cached(
                        _sess, "MONITOR_ATR_SL_MULT", default=0.8,
                    ),
                    atr_tp_multiplier=await settings_svc.get_float_cached(
                        _sess, "MONITOR_ATR_TP_MULT", default=0.4,
                    ),
                )
                persist_every_n = await settings_svc.get_int_cached(
                    _sess, "MONITOR_PERSIST_TICKS", default=2,
                )

            open_positions = await _load_open_positions()
            if open_positions:
                from app.services.live_providers import build_live_providers

                providers = build_live_providers()
                reconciler = Reconciler(
                    risk_manager=risk_manager,
                    state_repo=state_repo,
                )

                positions_to_persist: list[tuple[str, Decimal, Decimal]] = []
                for pos_state, long_symbol, short_symbol in open_positions:
                    # pos_state is a PositionState already constructed by
                    # _load_open_positions, with long_symbol / short_symbol
                    # pulled from the linked Opportunity.
                    ctx = providers.build_monitor_context(pos_state, long_symbol, short_symbol, config=config)
                    decision = evaluate_position(pos_state, ctx, config)
                    if decision.close_reason is not None:
                        result = await reconciler.close_position(
                            position_id=pos_state.id,
                            funding_collected=pos_state.funding_collected + decision.funding_collected_this_tick,
                            realized_pnl=pos_state.funding_collected,
                            fees_paid=Decimal("0"),
                            hold_duration_hours=Decimal(str(decision.hold_duration_hours)),
                            close_reason=decision.close_reason.value,
                        )
                        if result.success:
                            log.info(
                                "position_monitor.closed",
                                position_id=pos_state.id,
                                reason=decision.close_reason.value,
                                accrued=str(decision.funding_collected_this_tick),
                            )
                    else:
                        positions_to_persist.append((
                            pos_state.id,
                            pos_state.funding_collected + decision.funding_collected_this_tick,
                            Decimal("0"),
                        ))

                # Persist accrued funding every N ticks.
                persist_tick_counter += 1
                if positions_to_persist and persist_tick_counter >= persist_every_n:
                    persist_tick_counter = 0
                    async with db.session_factory() as session:
                        for pos_id, new_funding, new_unrealized in positions_to_persist:
                            await session.execute(_Position.__table__.update().where(
                                _Position.id == pos_id
                            ).values(
                                funding_collected=new_funding,
                                unrealized_pnl=new_unrealized,
                            ))
                        await session.commit()
                        log.info(
                            "position_monitor.persisted",
                            count=len(positions_to_persist),
                            accrued_total=str(sum(p[1] for p in positions_to_persist)),
                        )

            log.info(
                "position_monitor.tick",
                iteration=iteration,
                open=len(open_positions),
            )
        except Exception as exc:  # pragma: no cover -- defensive
            log.warning(
                "position_monitor.tick.failed",
                iteration=iteration,
                error=str(exc),
            )
        try:
            await asyncio.sleep(monitor_interval_s)
        except asyncio.CancelledError:
            log.info("position_monitor.cancelled", iteration=iteration)
            raise




async def _maybe_reset_funding_interval(
    risk_manager: RiskManager,
    state_repo: RiskStateRepository | None,
) -> None:
    """Reset R5 counter when a new funding interval has started.

    Funding settles every 1h, 4h, or 8h depending on the venue. We
    detect the boundary by comparing the current UTC timestamp rounded
    to the nearest hour against ``last_funding_interval_at``. On a
    change we reset the in-memory counter and persist it via the
    state_repo so a backend restart resumes with the right value.
    """
    from datetime import datetime
    now = datetime.now(UTC)
    # Compare against the hour boundary -- coarse enough to fire on any
    # venue but fine enough not to miss the 1h binance binance case.
    boundary = now.replace(minute=0, second=0, microsecond=0)
    last = risk_manager.daily.last_funding_interval_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    if last is not None and last >= boundary:
        return  # already reset this hour
    risk_manager.reset_funding_interval()
    risk_manager.daily.last_funding_interval_at = boundary
    if state_repo is not None:
        try:
            state = await state_repo.load()
            if state is not None:
                from dataclasses import replace as _replace
                await state_repo.update(_replace(
                    state,
                    entries_this_funding_interval=0,
                    last_funding_interval_at=boundary,
                ))
        except Exception as exc:  # pragma: no cover -- defensive
            log.warning("funding_bot.reset_persist_failed", error=str(exc))
    log.info("funding_bot.interval_reset", boundary=boundary.isoformat())
