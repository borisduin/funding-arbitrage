"""Regression tests for the scanner scheduler loop.

The loop is the production daemon entry point: it must run scan_once() on a
fixed cadence forever (or until stop_after), sleep between iterations, and
shut down cleanly on SIGTERM/Ctrl-C. These tests exercise the control flow
without touching the network or the database -- scan_once is monkeypatched.
"""

from __future__ import annotations

import asyncio

import pytest

import app.services.scanner as scanner_service


def _patch_sleep_to_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace asyncio.sleep inside the scanner module with a no-op awaitable.

    NOTE: we cannot replace ``asyncio.sleep`` on the imported module attribute
    with another call to ``asyncio.sleep`` -- that re-enters the patched
    name and recurses. The replacement must be an awaitable that does not
    call back into asyncio.sleep.
    """

    async def _zero_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(scanner_service.asyncio, "sleep", _zero_sleep)


@pytest.mark.asyncio
async def test_run_loop_stops_after_n_iterations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When stop_after is set, the loop must exit after exactly N iterations."""
    calls: list[int] = []

    async def fake_scan_once() -> int:
        calls.append(1)
        return 0

    monkeypatch.setattr(scanner_service, "scan_once", fake_scan_once)
    _patch_sleep_to_zero(monkeypatch)

    await scanner_service.run_loop(stop_after=3)

    assert len(calls) == 3


@pytest.mark.asyncio
async def test_run_loop_sleeps_interval_between_iterations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop must sleep SCANNER_INTERVAL_SECONDS between iterations."""
    sleep_calls: list[float] = []

    async def recording_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    async def fake_scan_once() -> int:
        return 0

    monkeypatch.setattr(scanner_service, "scan_once", fake_scan_once)
    monkeypatch.setattr(scanner_service.asyncio, "sleep", recording_sleep)
    monkeypatch.setattr(scanner_service.settings, "SCANNER_INTERVAL_SECONDS", 7.5)

    await scanner_service.run_loop(stop_after=2)

    # The loop sleeps between iterations but NOT after the last one (no
    # point waiting when we're about to exit). 2 iterations => 1 sleep.
    assert sleep_calls == [7.5]


@pytest.mark.asyncio
async def test_run_loop_continues_after_iteration_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A single iteration failure must not kill the loop."""
    call_count = 0

    async def flaky_scan_once() -> int:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise RuntimeError("transient ccxt hiccup")
        return 0

    monkeypatch.setattr(scanner_service, "scan_once", flaky_scan_once)
    _patch_sleep_to_zero(monkeypatch)

    await scanner_service.run_loop(stop_after=3)

    assert call_count == 3, "loop must keep going past a failing iteration"


@pytest.mark.asyncio
async def test_run_loop_cancelled_during_sleep_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIGTERM / Ctrl-C arrives while the loop is sleeping. Must propagate
    CancelledError so the FastAPI lifespan (or systemd) can shut down cleanly.
    """
    started = asyncio.Event()
    cancel_at_next_sleep = asyncio.Event()

    async def cancellable_sleep(_seconds: float) -> None:
        started.set()
        await cancel_at_next_sleep.wait()

    async def fake_scan_once() -> int:
        return 0

    monkeypatch.setattr(scanner_service, "scan_once", fake_scan_once)
    monkeypatch.setattr(scanner_service.asyncio, "sleep", cancellable_sleep)

    runner = asyncio.create_task(scanner_service.run_loop(stop_after=None))
    await started.wait()
    runner.cancel()
    cancel_at_next_sleep.set()

    with pytest.raises(asyncio.CancelledError):
        await runner
