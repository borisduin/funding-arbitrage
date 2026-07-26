"""Tests for scripts/run_tri_scanner.py (Fase 8.5 entry point).

Mirrors tests/unit/test_run_scanner_cli.py but for triangular:

- CLI flag parsing (--loop / SCANNER_LOOP env override)
- One-shot mode runs exactly 1 iteration
- Loop mode installs signal handlers for SIGTERM/SIGINT
- Periodic scan: in --loop mode, scan_tri_once(stream) is called every
  TRIANGULAR_INTERVAL_SECONDS
- Errors per iteration do NOT kill the loop
- Smoke: OrderbookStream is opened with the configured venues

Online integration (real ccxt WS) is NOT in this file - the dev workflow
is manual via docker compose -f docker-compose.dev.yml run --rm tri-scanner.
The tests here exercise the loop mechanics with a stub stream so CI
runs offline.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import scripts.run_tri_scanner as run_tri_mod


def _parse_args(argv, monkeypatch: pytest.MonkeyPatch):
    """Wrap argparse so we can drive the entry point with controlled argv."""
    monkeypatch.setattr("sys.argv", ["scripts.run_tri_scanner", *argv])
    return run_tri_mod._parse_args()


# ---------------------------------------------------------------------------
# 1. CLI parsing
# ---------------------------------------------------------------------------


def test_parse_args_default_is_one_shot(monkeypatch: pytest.MonkeyPatch) -> None:
    args = _parse_args([], monkeypatch)
    assert args.loop is False


def test_parse_args_loop_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    args = _parse_args(["--loop"], monkeypatch)
    assert args.loop is True


def test_parse_args_loop_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRI_SCANNER_LOOP", "true")
    args = _parse_args([], monkeypatch)
    assert args.loop is True


def test_parse_args_env_accepts_truthy_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in ("1", "yes", "TRUE", "True"):
        monkeypatch.setenv("TRI_SCANNER_LOOP", value)
        args = _parse_args([], monkeypatch)
        assert args.loop is True, f"env value {value!r} should set loop=True"


def test_parse_args_env_empty_string_means_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRI_SCANNER_LOOP", "")
    args = _parse_args([], monkeypatch)
    assert args.loop is False


# ---------------------------------------------------------------------------
# 2. One-shot mode end-to-end with a stub stream (no real network)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_shot_runs_exactly_one_scan_tri_then_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default (no --loop) runs scan_tri_once once and returns. The scanner
    loop must NOT block waiting for timer ticks."""
    sentinel = SimpleNamespace(scan_count=0, warmup_called_with=None)
    monkeypatch.setattr("sys.argv", ["scripts.run_tri_scanner"])

    class _FakeStream:
        def snapshot(self):
            return {}

    real_sleep = asyncio.sleep

    async def fake_sleep(_):
        await real_sleep(0)

    async def fake_warmup(stream):  # noqa: ARG001
        sentinel.warmup_called_with = "ok"

    async def fake_scan(stream):  # noqa: ARG001
        sentinel.scan_count += 1
        return 0

    async def fake_drive_stream(stream):  # noqa: ARG001
        return None

    monkeypatch.setattr(run_tri_mod, "build_orderbook_stream", lambda *a, **kw: _FakeStream())
    monkeypatch.setattr(run_tri_mod, "warmup_stream", fake_warmup)
    monkeypatch.setattr(run_tri_mod, "scan_tri_once", fake_scan)
    monkeypatch.setattr(run_tri_mod, "_drive_stream", fake_drive_stream)
    monkeypatch.setattr(run_tri_mod.asyncio, "sleep", fake_sleep)

    await run_tri_mod.main()

    assert sentinel.warmup_called_with == "ok"
    assert sentinel.scan_count == 1


# ---------------------------------------------------------------------------
# 3. Loop mode: runs forever unless cancelled (we cancel after 3 iterations)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_mode_calls_scan_tri_repeatedly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With --loop, the scanner calls scan_tri_once(stream) every
    TRIANGULAR_INTERVAL_SECONDS. We cap the loop to 3 iterations via
    the production ``max_iterations`` test knob (default None in prod)."""
    calls = {"n": 0}

    class _FakeStream:
        def snapshot(self):
            return {}

    async def fake_warmup(stream):  # noqa: ARG001
        pass

    async def fake_drive_stream(stream):  # noqa: ARG001
        return None

    real_sleep = asyncio.sleep

    async def fake_sleep(secs):
        await real_sleep(0)

    async def fake_scan(_stream):
        calls["n"] += 1
        return 0

    monkeypatch.setattr("sys.argv", ["scripts.run_tri_scanner", "--loop"])
    monkeypatch.setattr(run_tri_mod, "build_orderbook_stream", lambda *a, **kw: _FakeStream())
    monkeypatch.setattr(run_tri_mod, "warmup_stream", fake_warmup)
    monkeypatch.setattr(run_tri_mod, "_drive_stream", fake_drive_stream)
    monkeypatch.setattr(run_tri_mod, "scan_tri_once", fake_scan)
    monkeypatch.setattr(run_tri_mod.asyncio, "sleep", fake_sleep)

    await run_tri_mod.main(max_iterations=3)

    assert calls["n"] == 3, f"expected 3 scans, got {calls['n']}"


@pytest.mark.asyncio
async def test_loop_continues_after_per_iteration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If scan_tri_once raises (e.g. a venue disconnect), the loop logs and
    continues with the next interval. We cap the loop to 3 iterations."""
    call_log: list[str] = []

    class _FakeStream:
        def snapshot(self):
            return {}

    async def fake_warmup(stream):  # noqa: ARG001
        pass

    async def fake_drive_stream(stream):  # noqa: ARG001
        return None

    real_sleep = asyncio.sleep

    async def fake_sleep(_):
        await real_sleep(0)

    async def fake_scan(_stream):
        call_log.append("start")
        if len(call_log) <= 2:
            raise RuntimeError("transient ccxt error")
        return 0

    monkeypatch.setattr("sys.argv", ["scripts.run_tri_scanner", "--loop"])
    monkeypatch.setattr(run_tri_mod, "build_orderbook_stream", lambda *a, **kw: _FakeStream())
    monkeypatch.setattr(run_tri_mod, "warmup_stream", fake_warmup)
    monkeypatch.setattr(run_tri_mod, "_drive_stream", fake_drive_stream)
    monkeypatch.setattr(run_tri_mod, "scan_tri_once", fake_scan)
    monkeypatch.setattr(run_tri_mod.asyncio, "sleep", fake_sleep)

    await run_tri_mod.main(max_iterations=3)

    # The bounded loop tolerated the first 2 errors and called scan
    # once successfully on the third iteration.
    assert len(call_log) == 3


# ---------------------------------------------------------------------------
# 5. warmup_stream contract: yields back when stream has data OR after timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_warmup_stream_returns_when_stream_has_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """warmup_stream yields back to the caller once the OrderbookStream
    reports at least one venue with at least one (bid, ask) entry. This
    is the readiness contract: the scanner loop must only start firing
    once there is actual data to scan."""
    # Capture the real asyncio.sleep BEFORE patching it, so our fake
    # can use it (which would otherwise recurse via the monkeypatch).
    real_sleep = asyncio.sleep
    sleep_calls = {"n": 0}

    async def fake_sleep(secs):
        sleep_calls["n"] += 1
        # Use a near-zero real sleep so we yield to the event loop. The
        # captured `real_sleep` is identical to `asyncio.sleep` at the
        # moment of fixture entry (before the patch was applied).
        await real_sleep(0)

    snapshots = {"n": 0}

    class _Stream:
        def snapshot(self):
            snapshots["n"] += 1
            if snapshots["n"] >= 3:
                return {"binance": {"USDT/BTC": (1, 2)}}
            return {}

    monkeypatch.setattr(run_tri_mod.asyncio, "sleep", fake_sleep)

    await run_tri_mod.warmup_stream(_Stream(), max_wait_s=5.0)

    assert snapshots["n"] >= 3
    assert sleep_calls["n"] >= 2, "warmup must yield at least twice before data arrives"


@pytest.mark.asyncio
async def test_warmup_stream_returns_after_timeout_when_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the stream stays empty (e.g. all WS feeds down), warmup_stream
    returns after max_wait_s anyway, so the daemon can keep retrying
    rather than hanging on startup."""
    class _AlwaysEmpty:
        def snapshot(self):
            return {}

    real_sleep = asyncio.sleep
    sleeps = {"n": 0}

    async def fake_sleep(_):
        sleeps["n"] += 1
        await real_sleep(0)

    monkeypatch.setattr(run_tri_mod.asyncio, "sleep", fake_sleep)

    # Cap max_wait so the loop exits after a few iterations.
    await run_tri_mod.warmup_stream(_AlwaysEmpty(), max_wait_s=0.05)

    # We slept at least once but did not hang.
    assert sleeps["n"] >= 1


# ---------------------------------------------------------------------------
# 6. build_orderbook_stream wires the configured venues
# ---------------------------------------------------------------------------


def test_build_orderbook_stream_uses_configured_venues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_orderbook_stream instantiates OrderbookStream with the
    configured venues from settings. We monkey-patch the OrderbookStream
    class to capture the constructor args without touching the network.

    Fase 8.7: the default venues are ``binanceusdm`` (USD-M perpetuals)
    and ``bybit`` (spot). The ``binance`` ccxt id resolves to spot
    -- ``binanceusdm`` is the futures-only id we want for triangular
    cycles because the funding-rate scanner runs against the
    derivatives venue and triangular edges arise there too.
    """
    captured: dict[str, object] = {}

    class _StubStream:
        def __init__(self, venues, **kwargs):
            captured["venues"] = venues
            captured["kwargs"] = kwargs

    monkeypatch.setattr(run_tri_mod, "OrderbookStream", _StubStream)

    stream = run_tri_mod.build_orderbook_stream()

    assert isinstance(stream, _StubStream)
    venues_arg = captured["venues"]
    assert isinstance(venues_arg, list)
    assert "binanceusdm" in venues_arg, (
        "binanceusdm (USD-M perpetuals) is the canonical Binance venue id"
    )
    assert "bybit" in venues_arg
    # Symbols should be non-empty (was the empty-list bug prior to 8.1 fix).
    # The DB-backed ``TRIANGULAR_SYMBOLS_PER_VENUE`` may or may not be
    # present in tests; when missing the default [BTC/ETH/USDT] triplet
    # is used so each venue subscribes to >=3 symbols.
    symbols_arg = captured["kwargs"].get("symbols_per_venue", {})
    assert symbols_arg, "symbols_per_venue should not be empty"
    for venue, syms in symbols_arg.items():
        assert len(syms) >= 3, f"venue {venue} should subscribe to >=3 symbols, got {syms}"


# ---------------------------------------------------------------------------
# 7. Loop uses TRIANGULAR_INTERVAL_SECONDS (not SCANNER_INTERVAL_SECONDS)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_uses_triangular_interval_not_funding_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tri scanner reads TRIANGULAR_INTERVAL_SECONDS (5s default).
    Using SCANNER_INTERVAL_SECONDS (60s default) would starve triangles
    (their lifetime is sub-second). We bound the loop to 2 iterations
    via ``max_iterations`` (test-only kwarg on ``main``) so that the
    first sleep is exercised and we can observe the configured interval."""
    import importlib
    settings = importlib.import_module("app.core.config").settings

    _real_sleep = asyncio.sleep

    class _FakeStream:
        def snapshot(self):
            return {}

    async def fake_warmup(stream):  # noqa: ARG001
        pass

    async def fake_drive_stream(stream):  # noqa: ARG001
        return None

    seen_interval: list[float] = []

    async def fake_sleep(secs):
        seen_interval.append(secs)
        await _real_sleep(0)

    async def scan_proxy(stream):  # noqa: ARG001
        return 0

    monkeypatch.setattr("sys.argv", ["scripts.run_tri_scanner", "--loop"])
    monkeypatch.setattr(run_tri_mod, "build_orderbook_stream", lambda *a, **kw: _FakeStream())
    monkeypatch.setattr(run_tri_mod, "warmup_stream", fake_warmup)
    monkeypatch.setattr(run_tri_mod, "_drive_stream", fake_drive_stream)
    monkeypatch.setattr(run_tri_mod, "scan_tri_once", scan_proxy)
    monkeypatch.setattr(run_tri_mod.asyncio, "sleep", fake_sleep)

    # Pass max_iterations=2 so the production loop does:
    #   iter 1: scan. iterations=1 < max=2 -> sleep.
    #   iter 2: scan. iterations=2 >= max=2 -> break.
    # This exercises the sleep path once and we observe TRIANGULAR_INTERVAL_SECONDS.
    triangular_interval = float(settings.TRIANGULAR_INTERVAL_SECONDS)
    await run_tri_mod.main(max_iterations=2)

    assert seen_interval, "expected at least one sleep with the configured interval"
    secs = seen_interval[0]
    # The scanner uses TRIANGULAR_INTERVAL_SECONDS (NOT the funding
    # SCANNER_INTERVAL_SECONDS). Triangular cycles are sub-second, so
    # the funding interval would lose 99% of them.
    assert secs == triangular_interval, (
        f"loop used {secs}s but TRIANGULAR_INTERVAL_SECONDS="
        f"{triangular_interval}"
    )
    assert secs < settings.SCANNER_INTERVAL_SECONDS, (
        "guard: triangular interval must be smaller than funding interval"
    )
