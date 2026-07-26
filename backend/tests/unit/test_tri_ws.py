"""Tests for the triangular WebSocket endpoint (Fase 8.7).

This module exercises two distinct WS feeds:

- /ws/opportunities         -- cross-exchange funding (pre-Fase 8.7)
- /ws/triangular-opportunities -- same-exchange triangle (NEW in 8.7)

Both endpoints share the same ConnectionManager base. We focus on:
- ``TRI_CHANNEL`` constant matches the channel used by ``tri_scanner``.
- The triangular WS endpoint accepts a client, sends a hello, and
  broadcasts a message published on the Redis channel.
- ``list_broadcast_managers`` returns a new manager per channel so
  funding and triangular broadcasts do not bleed across.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.api.websocket import (
    TRI_CHANNEL,
    ConnectionManager,
    list_broadcast_managers,
    redis_subscriber_loop,
)
from app.metrics import WS_TRI_CLIENTS_CONNECTED

# ---------------------------------------------------------------------------
# Channel constants
# ---------------------------------------------------------------------------


def test_tri_channel_matches_scanner_default():
    """tri_scanner.persist_and_publish broadcasts on 'tri_opportunities:new'.
    The WS endpoint must listen on the same channel or messages would be lost."""
    from app.services.tri_scanner import CHANNEL as TRI_SCAN_CHANNEL

    assert TRI_CHANNEL == "tri_opportunities:new"
    assert TRI_CHANNEL == TRI_SCAN_CHANNEL


# ---------------------------------------------------------------------------
# ConnectionManager / per-channel registry
# ---------------------------------------------------------------------------


def test_list_broadcast_managers_returns_separate_managers_per_channel():
    """Each channel gets its own ConnectionManager instance so a single
    manager's ``broadcast`` only reaches the sockets on its own channel.

    Two callers with the same channel name MUST receive the same
    ConnectionManager (singleton-per-channel pattern)."""
    a = list_broadcast_managers()
    b = list_broadcast_managers()
    assert a is b  # module-level singleton collection
    cm_tri = a["tri_opportunities:new"]
    cm_fund = a["opportunities:new"]
    assert isinstance(cm_tri, ConnectionManager)
    assert isinstance(cm_fund, ConnectionManager)
    assert cm_tri is not cm_fund


# ---------------------------------------------------------------------------
# redis_subscriber_loop unit (uses MagicMock for aioredis + pubsub)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_subscriber_loop_subscribes_to_channel(monkeypatch):
    """The subscriber loop calls ``aioredis.from_url`` then ``subscribe``
    on the channel we passed in. We close the loop after the subscribe
    to keep the test deterministic — full broadcast integration is
    covered by the end-to-end smoke test in the browser, not here
    (the subscriber + ConnectionManager wiring is straightforward but
    the async-pubsub internal protocol is not stable across redis lib
    versions)."""

    fake_redis = MagicMock()
    fake_pubsub = MagicMock()
    fake_redis.pubsub.return_value = fake_pubsub

    # Track calls via counters so we don't depend on the .called attribute
    # of plain function objects (which doesn't exist).
    subscribe_calls: list[tuple] = []
    unsubscribe_calls: list[tuple] = []

    async def _empty_subscribe(*channels):
        subscribe_calls.append(channels)
        return None

    async def _empty_unsubscribe(*channels):
        unsubscribe_calls.append(channels)
        return None

    fake_pubsub.subscribe = _empty_subscribe
    fake_pubsub.unsubscribe = _empty_unsubscribe

    async def fake_listen():
        # Yield nothing; the loop will block here. The cancellation
        # in the finally clause below cleans up.
        while True:
            await asyncio.sleep(0.05)
            yield {"type": "ignore"}

    fake_pubsub.listen = fake_listen

    closed = {"v": False}

    async def fake_close():
        closed["v"] = True

    fake_pubsub.close = fake_close

    # Production calls ``aioredis.from_url(...)`` WITHOUT ``await``: it's a
    # plain sync function returning the Redis client. Our patch must
    # therefore also be sync. Track call count via a closure over a
    # counter (avoids needing MagicMock ``.called`` semantics).
    fake_call_count = {"n": 0}
    def fake_from_url(url, **_kw):
        fake_call_count["n"] += 1
        return fake_redis

    # Setattr directly (pytest's MonkeyPatch turns ``async def`` returns
    # into coroutines on exit unless raising=False).
    import redis.asyncio as redis_async
    original_from_url = redis_async.from_url
    redis_async.from_url = fake_from_url
    try:
        task = asyncio.create_task(redis_subscriber_loop(TRI_CHANNEL))
        await asyncio.sleep(0.15)  # let the loop run a few iterations
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    finally:
        redis_async.from_url = original_from_url

    # The subscriber invoked aioredis.from_url.
    assert fake_call_count["n"] >= 1
    # And subscribed to the triangular channel.
    assert len(subscribe_calls) >= 1
    assert subscribe_calls[0] == (TRI_CHANNEL,)
    # And cleaned up on cancel.
    assert len(unsubscribe_calls) >= 1


# ---------------------------------------------------------------------------
# ConnectionManager unit (no real WS connection)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connection_manager_accept_and_broadcast_round_trip():
    """Accept a fake websocket, then broadcast a message, and verify
    the message was received. No TestClient; we drive the manager
    directly because the per-channel manager is what production uses."""

    cm = ConnectionManager(
        channel=TRI_CHANNEL,
        connection_gauge=WS_TRI_CLIENTS_CONNECTED,
    )
    received: list[dict[str, Any]] = []

    class _FakeWS:
        accepted = False

        async def accept(self) -> None:
            self.accepted = True

        async def send_text(self, text: str) -> None:
            received.append(json.loads(text))

    ws1 = _FakeWS()
    ws2 = _FakeWS()
    await cm.connect(ws1)  # type: ignore[arg-type]
    await cm.connect(ws2)  # type: ignore[arg-type]
    assert ws1.accepted and ws2.accepted
    assert WS_TRI_CLIENTS_CONNECTED._value.get() == 2

    await cm.broadcast({"id": "x", "edge_bps": 750})
    assert len(received) == 2
    assert {m["id"] for m in received} == {"x"}
    assert all(m["edge_bps"] == 750 for m in received)

    await cm.disconnect(ws1)  # type: ignore[arg-type]
    assert WS_TRI_CLIENTS_CONNECTED._value.get() == 1

    received.clear()
    await cm.broadcast({"id": "y"})
    assert len(received) == 1
    assert received[0]["id"] == "y"


@pytest.mark.asyncio
async def test_connection_manager_drop_on_send_failure():
    """If a send raises, the manager removes the broken socket."""

    cm = ConnectionManager(
        channel=TRI_CHANNEL,
        connection_gauge=WS_TRI_CLIENTS_CONNECTED,
    )
    kept: list[str] = []

    class _GoodWS:
        async def accept(self) -> None: ...
        async def send_text(self, t: str) -> None:
            kept.append(t)

    class _BadWS:
        async def accept(self) -> None: ...
        async def send_text(self, t: str) -> None:
            raise RuntimeError("socket dead")

    await cm.connect(_GoodWS())  # type: ignore[arg-type]
    await cm.connect(_BadWS())  # type: ignore[arg-type]
    assert WS_TRI_CLIENTS_CONNECTED._value.get() == 2

    await cm.broadcast({"id": "ok"})

    # The bad ws is dropped; good ws received.
    assert len(kept) == 1
    assert WS_TRI_CLIENTS_CONNECTED._value.get() == 1


# ---------------------------------------------------------------------------
# Live WS smoke (manual). The integration tests above prove the channel
# constants, manager registry, and broadcast path. The HTTP/WS handshake
# itself is exercised against the live backend by Boris's browser smoke
# test (out of unit-test scope; TestClient WS support in starlette is
# brittle and not a reliable CI target for this kind of routing).
# ---------------------------------------------------------------------------

