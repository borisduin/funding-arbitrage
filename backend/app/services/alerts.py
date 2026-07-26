"""Trade alerts (Fase 8.8) -- notify operator when the bot opens or closes a position.

Why a stub?
    Boris hasn't wired a Telegram bot token yet, so the default sink
    is a structlog event. When the operator sets ``ALERTS_WEBHOOK_URL``
    (or the future ``ALERTS_TELEGRAM_TOKEN``) the dispatch function
    fires the HTTP POST in the background. The stub log is the
    audit trail the operator can grep while developing.

Public API:
    - ``alert(event, **fields)`` -- fire-and-forget notification.
    - ``configure(webhook_url=...)`` -- runtime hook for the
      ``/settings`` endpoint to set the URL without a restart.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import structlog

log = structlog.get_logger(__name__)


class _AlertSink:
    """Lazy-configured alert dispatcher.

    Reads ``ALERTS_WEBHOOK_URL`` from the env on first call so a
    config change is picked up without a restart.
    """

    def __init__(self) -> None:
        self._webhook_url: str | None = None
        self._loaded_at: float = 0.0

    def _refresh(self) -> str | None:
        """Reload the webhook URL from the env if the cache is older than 30s."""
        import time
        now = time.monotonic()
        if now - self._loaded_at > 30.0:
            self._webhook_url = os.getenv("ALERTS_WEBHOOK_URL") or None
            self._loaded_at = now
        return self._webhook_url

    async def dispatch(self, event: str, fields: dict[str, Any]) -> None:
        """Send a notification. Always logs; POSTs to webhook if configured."""
        log.info(f"alert.{event}", **fields)
        url = self._refresh()
        if url is None:
            return
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(
                    url,
                    json={"event": event, "fields": {k: str(v) for k, v in fields.items()}},
                )
        except Exception as exc:  # pragma: no cover -- defensive
            log.warning("alert.webhook_failed", error=str(exc), url=url)


_sink = _AlertSink()


def configure(*, webhook_url: str | None = None) -> None:
    """Hot-reload the webhook URL. Call from the /settings handler."""
    if webhook_url is not None:
        _sink._webhook_url = webhook_url
        _sink._loaded_at = 0.0  # force re-read next call


async def alert(event: str, **fields: Any) -> None:
    """Fire-and-forget alert. ``event`` becomes the structlog key suffix."""
    await _sink.dispatch(event, fields)


# ---------------------------------------------------------------------------
# Convenience helpers for the common cases
# ---------------------------------------------------------------------------


async def trade_opened(opportunity_id: str, asset: str, position_id: str) -> None:
    await alert(
        "trade_opened",
        opportunity_id=opportunity_id,
        asset=asset,
        position_id=position_id,
    )


async def trade_closed(
    position_id: str,
    asset: str,
    reason: str,
    realized_pnl: str,
    funding_collected: str,
    hold_duration_hours: str,
) -> None:
    await alert(
        "trade_closed",
        position_id=position_id,
        asset=asset,
        reason=reason,
        realized_pnl=realized_pnl,
        funding_collected=funding_collected,
        hold_duration_hours=hold_duration_hours,
    )


async def risk_halt(reason: str, **fields: Any) -> None:
    await alert("risk_halt", reason=reason, **fields)
