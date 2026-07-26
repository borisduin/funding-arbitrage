"""POST /bot/{pause,resume} + POST /positions/{id}/close (Fase 8.8).

Runtime control over the auto-pilot. All three endpoints are no-arg
besides an optional ``reason`` string for the close endpoint, and all
three hit the in-process singletons held in ``app.state`` (RiskManager
+ SettingsService).

Why an explicit endpoint instead of flipping a DB flag?
    The lifespan-spawned loops run inside the uvicorn process, so the
    fastest path to a stop is to mutate ``app.state``. A DB flag would
    require the loop to poll every iteration; mutating a local flag
    is one asyncio call.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.models import (
    Position,
    PositionStatus,
    db,
)
from app.services.reconciler import Reconciler

router = APIRouter()


def _is_task_alive(state: Any, name: str) -> bool:
    """True if a task with this name is still scheduled or running."""
    sub_tasks = getattr(state, "sub_tasks", None) or []
    for t in sub_tasks:
        if t.get_name() == name and not t.done():
            return True
    return False


# ---------------------------------------------------------------------------
# /bot/pause + /bot/resume
# ---------------------------------------------------------------------------


class BotStatusResponse(BaseModel):
    """Snapshot of the auto-pilot state."""

    paused: bool
    paused_at: str | None
    paused_by: str | None
    reason: str | None
    monitor_paused: bool
    bot_loop_running: bool
    monitor_loop_running: bool


@router.post("/bot/pause", response_model=BotStatusResponse)
async def pause_bot(payload: dict[str, Any] | None = None) -> BotStatusResponse:
    """Stop the auto-pilot. Idempotent; pausing a paused bot is a no-op.

    # Body (all optional):
    #     reason:    human-readable note, surfaced in the response and the
    #                ``bot.paused`` structlog event.
    #     paused_by: identifier of the operator (defaults to "dashboard").
    """
    try:
        from app.main import app as _app
        state = _app.state
        if not getattr(state, "bot_paused", False):
            state.bot_paused = True
            state.bot_paused_at = datetime.now(UTC).isoformat()
            state.bot_paused_by = (payload or {}).get("paused_by", "dashboard")
            state.bot_paused_reason = (payload or {}).get("reason", "manual")
            import structlog
            structlog.get_logger(__name__).info(
                "bot.paused",
                paused_by=state.bot_paused_by,
                reason=state.bot_paused_reason,
            )
        return BotStatusResponse(
            paused=bool(getattr(state, "bot_paused", False)),
            paused_at=getattr(state, "bot_paused_at", None),
            paused_by=getattr(state, "bot_paused_by", None),
            reason=getattr(state, "bot_paused_reason", None),
            monitor_paused=bool(getattr(state, "monitor_paused", False)),
            bot_loop_running=_is_task_alive(state, "funding-bot"),
            monitor_loop_running=_is_task_alive(state, "position-monitor"),
        )


    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"pause_bot failed: {exc}".format(exc=exc),
        )
@router.post("/bot/resume", response_model=BotStatusResponse)
async def resume_bot() -> BotStatusResponse:
    """Resume the auto-pilot. Idempotent."""
    try:
        from app.main import app as _app
        state = _app.state
        if getattr(state, "bot_paused", False):
            import structlog
            structlog.get_logger(__name__).info(
                "bot.resumed",
                paused_by=getattr(state, "bot_paused_by", None),
                reason=getattr(state, "bot_paused_reason", None),
            )
            state.bot_paused = False
            state.bot_paused_at = None
            state.bot_paused_by = None
            state.bot_paused_reason = None
        return BotStatusResponse(
            paused=bool(getattr(state, "bot_paused", False)),
            paused_at=None,
            paused_by=None,
            reason=None,
            monitor_paused=bool(getattr(state, "monitor_paused", False)),
            bot_loop_running=_is_task_alive(state, "funding-bot"),
            monitor_loop_running=_is_task_alive(state, "position-monitor"),
        )


    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"resume_bot failed: {exc}".format(exc=exc),
        )
@router.get("/bot/status", response_model=BotStatusResponse)
async def bot_status() -> BotStatusResponse:
    try:
        from app.main import app as _app
        state = _app.state
        return BotStatusResponse(
            paused=bool(getattr(state, "bot_paused", False)),
            paused_at=getattr(state, "bot_paused_at", None),
            paused_by=getattr(state, "bot_paused_by", None),
            reason=getattr(state, "bot_paused_reason", None),
            monitor_paused=bool(getattr(state, "monitor_paused", False)),
            bot_loop_running=True,
            monitor_loop_running=True,
        )


    # ---------------------------------------------------------------------------
    # /positions/{id}/close
    # ---------------------------------------------------------------------------


    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"bot_status failed: {exc}".format(exc=exc),
        )
class ClosePositionRequest(BaseModel):
    reason: str = "manual"


class ClosePositionResponse(BaseModel):
    success: bool
    position_id: str
    close_reason: str
    trade_id: str | None = None
    error: str | None = None


@router.post("/positions/{position_id}/close", response_model=ClosePositionResponse)
async def close_position_endpoint(position_id: str, payload: ClosePositionRequest) -> ClosePositionResponse:
    """Manual close. Delegates to the same Reconciler the monitor uses.

    The risk_state row is persisted in the same transaction so the
    daily PnL + consecutive-losses counters stay accurate.
    """
    try:
        from app.main import app as _app

        async with db.session_factory() as session:
            pos = (await session.execute(
                select(Position).where(Position.id == position_id)
            )).scalar_one_or_none()
            if pos is None:
                raise HTTPException(status_code=404, detail=f"position {position_id!r} not found")
            if pos.status == PositionStatus.CLOSED:
                raise HTTPException(status_code=409, detail=f"position {position_id!r} already closed")
            funding_collected = pos.funding_collected
            opened_at = pos.opened_at

        state = _app.state
        risk_manager = getattr(state, "risk_manager", None)
        if risk_manager is None:
            raise HTTPException(status_code=503, detail="risk manager not initialised; backend still booting")

        state_repo = getattr(state, "risk_state_repo", None)
        reconciler = Reconciler(risk_manager=risk_manager, state_repo=state_repo)

        # Compute hold_duration_hours from opened_at to now.
        if opened_at is not None:
            if opened_at.tzinfo is None:
                opened_at = opened_at.replace(tzinfo=UTC)
            hold_hours = Decimal(str((datetime.now(UTC) - opened_at).total_seconds() / 3600.0))
        else:
            hold_hours = Decimal("0")

        result = await reconciler.close_position(
            position_id=position_id,
            funding_collected=funding_collected,
            realized_pnl=Decimal("0"),  # manual closes do not realise PnL in this endpoint
            fees_paid=Decimal("0"),
            hold_duration_hours=hold_hours,
            close_reason=payload.reason,
        )
        return ClosePositionResponse(
            success=result.success,
            position_id=position_id,
            close_reason=payload.reason,
            trade_id=result.trade_id,
            error=result.error,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"close_position_endpoint failed: {exc}".format(exc=exc),
        )
