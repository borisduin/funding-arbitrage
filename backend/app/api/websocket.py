"""
WebSocket endpoints for live opportunity feeds (Fase 0-5 funding, Fase 8.7 triangular).

Architecture:

    scanner service (per channel)  --> writes opportunity to DB
                                    --> publishes JSON to a Redis channel:
                                        - "opportunities:new"      (funding)
                                        - "tri_opportunities:new"  (triangular)
    backend lifespan              --> spawns ONE subscriber task per channel.
                                     Each task listens to Redis on that channel
                                     and pushes every message into the channel's
                                     own ConnectionManager.
    WS clients                     --> connect to /ws/opportunities
                                         or /ws/triangular-opportunities,
                                         receive JSON,
                                         can send "ping" for liveness checks.

Why one subscriber per channel (not per WS client)?
    - Redis pub/sub is fan-out: a single subscriber receives every
      published message once. With N clients, we still pay one Redis
      subscription. Fan-out to N WebSockets happens in-process.
    - Avoids N parallel Redis connections (which would trigger its own
      client-limit warnings under load).
    - Each channel has its own ConnectionManager so a triangular
      message is never sent to a funding client (or vice versa).

Why per-channel ConnectionManager instances (not one global)?
    - "Loose coupling": adding a third channel (e.g. cycles) does NOT
      require touching the funding path. A failure in the triangular
      loop cannot starve the funding broadcast.
    - Per-channel counters via ``WS_TRI_CLIENTS_CONNECTED`` etc. give
      Grafana a clean view into which feed is hot.

Reference: https://fastapi.tiangolo.com/advanced/websockets/
"""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any

import redis.asyncio as aioredis
import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.config import settings
from app.metrics import WS_CLIENTS_CONNECTED, WS_TRI_CLIENTS_CONNECTED

log = structlog.get_logger(__name__)
router = APIRouter()

# Redis channels used by the scanners + their dedicated WS endpoints.
# Centralized so the scanner module and the subscriber agree on the name.
CHANNEL = "opportunities:new"
TRI_CHANNEL = "tri_opportunities:new"

# Which counter a channel updates when clients connect/disconnect.
# Adding a new channel = one entry here plus one Manager in
# ``_BROADCAST_MANAGERS``.
_CONNECTION_COUNTERS: dict[str, Any] = {
    CHANNEL: WS_CLIENTS_CONNECTED,
    TRI_CHANNEL: WS_TRI_CLIENTS_CONNECTED,
}


class ConnectionManager:
    """Tracks active WebSocket clients on ONE channel and broadcasts to them.

    One instance per channel; see ``list_broadcast_managers``. Sharing a
    manager across channels would leak messages from one feed to
    another.
    """

    def __init__(self, channel: str, *, connection_gauge) -> None:
        self._channel = channel
        self._connection_gauge = connection_gauge
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    @property
    def channel(self) -> str:
        return self._channel

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._connections.add(ws)
            count = len(self._connections)
        # Prometheus gauge: live WebSocket client count on this channel.
        self._connection_gauge.set(count)
        log.info(
            "ws.channel.connected",
            channel=self._channel, total=count,
        )

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(ws)
            count = len(self._connections)
        self._connection_gauge.set(count)
        log.info(
            "ws.channel.disconnected",
            channel=self._channel, total=count,
        )

    async def broadcast(self, message: dict[str, Any]) -> None:
        """Send a JSON message to all clients on this channel. Errors
        on individual sockets are logged and the socket is removed."""
        text = json.dumps(message, default=str)
        # Snapshot under lock so we can iterate outside the lock.
        async with self._lock:
            targets = list(self._connections)
        for ws in targets:
            try:
                await ws.send_text(text)
            except Exception as e:
                log.warning(
                    "ws.channel.send_failed",
                    channel=self._channel, error=str(e),
                )
                # Schedule disconnect outside this call (best-effort cleanup).
                with suppress(Exception):
                    await self.disconnect(ws)


# Per-channel managers (singleton, module-level). ``redis_subscriber_loop``
# reads from this registry when it spawns.
_BROADCAST_MANAGERS: dict[str, ConnectionManager] = {
    channel: ConnectionManager(
        channel=channel,
        connection_gauge=gauge,
    )
    for channel, gauge in _CONNECTION_COUNTERS.items()
}


def list_broadcast_managers() -> dict[str, ConnectionManager]:
    """Return the channel -> ConnectionManager registry.

    Public so tests can reach the per-channel manager directly to drive
    broadcasts without spinning up a real Redis subscriber.
    """
    return _BROADCAST_MANAGERS


async def redis_subscriber_loop(channel: str = CHANNEL) -> None:
    """Subscribe to a channel forever, push messages to that channel's
    ConnectionManager. Restarts on transient errors with exponential
    backoff. Cancelled cleanly on shutdown.

    Args:
        channel: Redis channel name. Must match one of the constants
            declared at module top (or any new channel registered via
            ``_CONNECTION_COUNTERS``). Defaults to ``CHANNEL`` so the
            historic single-channel signature keeps working.
    """
    manager = _BROADCAST_MANAGERS.get(channel)
    if manager is None:
        log.error(
            "ws.subscriber.unknown_channel",
            channel=channel,
            known_channels=list(_BROADCAST_MANAGERS.keys()),
        )
        return

    backoff = 1.0
    pubsub = None  # Hoisted so the finally clause can clean up on cancel.
    try:
        while True:
            redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            pubsub = redis.pubsub()
            await pubsub.subscribe(channel)
            log.info(
                "ws.subscriber.started",
                channel=channel, redis=settings.REDIS_URL,
            )
            backoff = 1.0
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    data = json.loads(message["data"])
                except (json.JSONDecodeError, KeyError, TypeError) as e:
                    log.warning(
                        "ws.subscriber.bad_message",
                        channel=channel, error=str(e),
                    )
                    continue
                await manager.broadcast(data)
    except asyncio.CancelledError:
        log.info("ws.subscriber.cancelled", channel=channel)
        raise
    except Exception as e:
        log.warning(
            "ws.subscriber.error",
            channel=channel, error=str(e), backoff=backoff,
        )
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30.0)
    finally:
        # Best-effort cleanup so the redis client doesn't leak a
        # subscription on cancellation. We do not await re-raises; the
        # outer CancelledError propagates untouched.
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(channel)
            except Exception:
                pass
            try:
                await pubsub.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# WS endpoints
# ---------------------------------------------------------------------------


@router.websocket("/opportunities")
async def stream_opportunities(ws: WebSocket) -> None:
    """Stream cross-exchange funding opportunities (long+short per row)."""
    manager = _BROADCAST_MANAGERS[CHANNEL]
    await manager.connect(ws)
    try:
        await ws.send_text(json.dumps({
            "type": "hello",
            "msg": "opportunities stream ready",
            "channel": CHANNEL,
        }))
        while True:
            data = await ws.receive_text()
            if data == "ping":
                await ws.send_text("pong")
            elif data == "hello":
                await ws.send_text(json.dumps({"type": "hello", "msg": "ack"}))
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(ws)


@router.websocket("/triangular-opportunities")
async def stream_triangular_opportunities(ws: WebSocket) -> None:
    """Stream triangular same-exchange cycles (Fase 8.7).

    Mirrors ``/opportunities`` in shape. The broadcast feed comes from
    ``tri_scanner.persist_and_publish`` which writes to Redis channel
    ``tri_opportunities:new``.
    """
    manager = _BROADCAST_MANAGERS[TRI_CHANNEL]
    await manager.connect(ws)
    try:
        await ws.send_text(json.dumps({
            "type": "hello",
            "msg": "triangular opportunities stream ready",
            "channel": TRI_CHANNEL,
        }))
        while True:
            data = await ws.receive_text()
            if data == "ping":
                await ws.send_text("pong")
            elif data == "hello":
                await ws.send_text(json.dumps({"type": "hello", "msg": "ack"}))
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(ws)


__all__ = [
    "router",
    "ConnectionManager",
    "redis_subscriber_loop",
    "list_broadcast_managers",
    "CHANNEL",
    "TRI_CHANNEL",
]
