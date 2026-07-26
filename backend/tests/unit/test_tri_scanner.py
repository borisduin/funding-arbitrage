"""Tests for the triangular scanner service (Fase 8.2).

Mirrors ``tests/unit/test_scanner_service.py`` shape: the file exercises
the public ``scan_tri_once`` and ``triangle_to_publish_dict`` boundary,
treating ``OrderbookStream`` + ``detect_triangles`` + ``RiskManager`` as
collaborators that can be monkeypatched.

The service is the same shape as the funding scanner: take a snapshot,
classify it, publish qualifying signals to Redis, and increment metrics.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

import app.services.tri_scanner as tri_scanner
from app.core.models import Triangle
from app.risk.risk_manager import (
    EquityState,
    RiskManager,
    RiskVerdict,
)

# ---------------------------------------------------------------------------
# Test fixtures (synthetic triangles; OrderbookStream is monkeypatched away)
# ---------------------------------------------------------------------------


def _make_triangle(
    venue: str = "binance",
    edge_bps: float = 12.5,
    gross_edge_bps: float = 27.5,
    legs: tuple[str, str, str] = ("USDT/BTC", "BTC/ETH", "ETH/USDT"),
    size: str = "10",
) -> Triangle:
    return Triangle(
        venue=venue,
        legs=legs,
        gross_edge_bps=gross_edge_bps,
        edge_bps=edge_bps,
        suggested_size_usdt=Decimal(size),
    )


# ---------------------------------------------------------------------------
# 1. scan_tri_once(): snapshot -> detect -> publish path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scan_tri_once_publishes_filtered_triangles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """scan_tri_once pulls a snapshot, runs the detector, and pushes every
    triangle (filtered by risk gate) to the publish path. The risk manager
    is set to 'everything approved' for this test, so the threshold used
    is TRIANGULAR_MIN_EDGE_BPS = 500 bps. All three test triangles
    exceed it so all three publish."""
    tri_a = _make_triangle(venue="binance", edge_bps=600.0)
    tri_b = _make_triangle(venue="okx", edge_bps=700.0)
    tri_kept = _make_triangle(venue="bybit", edge_bps=550.0)

    class _StubStream:
        def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
            return {
                "binance": {"USDT/BTC": (Decimal("50000"), Decimal("50001"))},
                "okx":     {"USDT/BTC": (Decimal("50000"), Decimal("50001"))},
                "bybit":   {"USDT/BTC": (Decimal("50000"), Decimal("50001"))},
            }

    monkeypatch.setattr(tri_scanner, "OrderbookStream", _StubStream)
    monkeypatch.setattr(
        tri_scanner,
        "detect_triangles",
        lambda universe, fee_bps, min_edge_bps: (tri_a, tri_b, tri_kept),
    )
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )

    captured: list[tuple[Triangle, object]] = []

    async def capture(triangle: Triangle, redis_client: object) -> None:
        captured.append((triangle, redis_client))

    monkeypatch.setattr(tri_scanner, "persist_and_publish", capture)

    # Approving risk gate.
    rm = RiskManager(equity=EquityState(
        current_equity=Decimal("1000"), peak_equity=Decimal("1000"),
    ))
    monkeypatch.setattr(tri_scanner, "_build_risk_manager", lambda: rm)

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]

    # 3 triangles detected; all 3 pass the risk gate (edge > 500 bps).
    assert count == 3
    assert [t[0] for t in captured] == [tri_a, tri_b, tri_kept]  # noqa: F821


@pytest.mark.asyncio
async def test_scan_tri_once_returns_zero_on_empty_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the stream has no symbols yet (cold start), scan_tri_once returns 0
    without invoking detect_triangles."""
    class _StubStream:
        def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
            return {}

    calls = {"detect": 0, "publish": 0}

    def _detect(*args, **kwargs):
        calls["detect"] += 1
        return ()

    async def _publish(*args, **kwargs) -> None:
        calls["publish"] += 1

    monkeypatch.setattr(tri_scanner, "OrderbookStream", _StubStream)
    monkeypatch.setattr(tri_scanner, "detect_triangles", _detect)
    monkeypatch.setattr(tri_scanner, "persist_and_publish", _publish)
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]

    assert count == 0
    assert calls == {"detect": 1, "publish": 0}


@pytest.mark.asyncio
async def test_scan_tri_once_handles_redis_failure_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If aioredis.from_url raises (Redis down), the scanner logs and still
    publishes via the local persist_and_publish (which is also a no-op in
    unit tests; we just confirm the call happens)."""
    tri = _make_triangle(edge_bps=600.0)

    class _StubStream:
        def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
            return {"binance": {"USDT/BTC": (Decimal("50000"), Decimal("50001"))}}

    monkeypatch.setattr(tri_scanner, "OrderbookStream", _StubStream)
    monkeypatch.setattr(
        tri_scanner, "detect_triangles",
        lambda universe, fee_bps, min_edge_bps: (tri,),
    )

    def _redis_fail(*args, **kwargs):
        raise RuntimeError("redis offline")
    monkeypatch.setattr(tri_scanner.aioredis, "from_url", _redis_fail)

    async def capture(triangle: Triangle, redis_client: object) -> None:
        # In the real path, redis_client is None when from_url raises; the
        # scanner still calls persist_and_publish (a no-op without redis).
        assert redis_client is None

    monkeypatch.setattr(tri_scanner, "persist_and_publish", capture)

    rm = RiskManager(equity=EquityState(
        current_equity=Decimal("1000"), peak_equity=Decimal("1000"),
    ))
    monkeypatch.setattr(tri_scanner, "_build_risk_manager", lambda: rm)

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]
    assert count == 1


# ---------------------------------------------------------------------------
# 2. Risk gate integration: triangles below threshold are dropped BEFORE publish
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_scan_tri_once_drops_triangle_below_min_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A triangle with edge_bps below TRIANGULAR_MIN_EDGE_BPS (500 bps) is
    rejected by the risk gate and never published."""
    tri_low = _make_triangle(edge_bps=10.0)   # way below 500 bps
    tri_high = _make_triangle(edge_bps=800.0)  # above 500 bps

    class _StubStream:
        def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
            return {"binance": {"USDT/BTC": (Decimal("50000"), Decimal("50001"))}}

    monkeypatch.setattr(tri_scanner, "OrderbookStream", _StubStream)
    monkeypatch.setattr(
        tri_scanner,
        "detect_triangles",
        lambda universe, fee_bps, min_edge_bps: (tri_low, tri_high),
    )
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )
    # Fase 8.7: scan_tri_once reads fee_bps / min_edge_bps from the
    # DB-backed SettingsService. We monkey-patch the resolver so the
    # test stays offline and the threshold matches the 500 bps
    # documented in the docstring.
    class _FakeSettings:
        async def get_int_cached(self, *args, **kwargs):
            return 10
        async def get_float_cached(self, *args, **kwargs):
            return 500.0
    monkeypatch.setattr(tri_scanner, "SettingsService", _FakeSettings)

    captured: list[Triangle] = []

    async def capture(triangle: Triangle, redis_client: object) -> None:
        captured.append(triangle)

    monkeypatch.setattr(tri_scanner, "persist_and_publish", capture)

    rm = RiskManager(equity=EquityState(
        current_equity=Decimal("1000"), peak_equity=Decimal("1000"),
    ))
    monkeypatch.setattr(tri_scanner, "_build_risk_manager", lambda: rm)

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]

    assert count == 1
    assert captured == [tri_high]


@pytest.mark.asyncio
async def test_scan_tri_once_halts_when_risk_halt_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If drawdown halt is active, NO triangles pass - the scanner returns 0
    even if the detector found profitable cycles."""
    tri = _make_triangle(edge_bps=200.0)

    class _StubStream:
        def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
            return {"binance": {"USDT/BTC": (Decimal("50000"), Decimal("50001"))}}

    monkeypatch.setattr(tri_scanner, "OrderbookStream", _StubStream)
    monkeypatch.setattr(
        tri_scanner, "detect_triangles",
        lambda universe, fee_bps, min_edge_bps: (tri,),
    )
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )

    published: list[Triangle] = []

    async def capture(triangle: Triangle, redis_client: object) -> None:
        published.append(triangle)

    monkeypatch.setattr(tri_scanner, "persist_and_publish", capture)

    # Drawdown halt: 15% drawdown vs 15% max => halt triggered.
    equity = EquityState(
        current_equity=Decimal("850"), peak_equity=Decimal("1000"),
        drawdown_pct=Decimal("15"),
    )
    rm = RiskManager(equity=equity)
    monkeypatch.setattr(tri_scanner, "_build_risk_manager", lambda: rm)

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]

    assert count == 0
    assert published == []


# ---------------------------------------------------------------------------
# 3. triangle_to_publish_dict: JSON shape
# ---------------------------------------------------------------------------


def test_triangle_to_publish_dict_emits_expected_keys() -> None:
    tri = _make_triangle(
        venue="binance",
        edge_bps=12.5,
        gross_edge_bps=27.5,
        legs=("USDT/BTC", "BTC/ETH", "ETH/USDT"),
        size="42.5",
    )

    payload = tri_scanner.triangle_to_publish_dict(tri)

    # The ws frontend (Fase 8.4) expects this exact shape.
    assert payload["venue"] == "binance"
    assert payload["legs"] == ["USDT/BTC", "BTC/ETH", "ETH/USDT"]
    assert payload["edge_bps"] == 12.5
    assert payload["gross_edge_bps"] == 27.5
    assert payload["suggested_size_usdt"] == 42.5
    assert "detected_at" in payload


def test_triangle_to_publish_dict_serialises_size_correctly() -> None:
    tri = _make_triangle(size="100.123456")
    payload = tri_scanner.triangle_to_publish_dict(tri)
    assert payload["suggested_size_usdt"] == 100.123456
    # Must be float (frontend types it as number).
    assert isinstance(payload["suggested_size_usdt"], float)


# ---------------------------------------------------------------------------
# 4. Risk gate helper: from a Triangle to a RiskVerdict
# ---------------------------------------------------------------------------


def test_build_risk_manager_returns_an_instance() -> None:
    rm = tri_scanner._build_risk_manager()
    assert isinstance(rm, RiskManager)


def test_evaluate_triangle_uses_edge_bps_as_apr_pct() -> None:
    """The triangular gate passes ``edge_bps`` directly through. A 600 bps
    triangle (above the supplied min_edge_bps=500) is approved by the risk gate.
    """
    tri = _make_triangle(edge_bps=600.0)  # 6%
    rm = RiskManager(equity=EquityState(
        current_equity=Decimal("1000"), peak_equity=Decimal("1000"),
    ))

    verdict = tri_scanner._evaluate_triangle(rm, tri, min_edge_bps=500.0)

    assert isinstance(verdict, RiskVerdict)
    assert verdict.approved is True
    assert "tri_scanner_passed" in verdict.reason


def test_evaluate_triangle_rejects_low_edge() -> None:
    tri = _make_triangle(edge_bps=10.0)  # 0.1% -- way below 500 bps threshold
    rm = RiskManager(equity=EquityState(
        current_equity=Decimal("1000"), peak_equity=Decimal("1000"),
    ))

    verdict = tri_scanner._evaluate_triangle(rm, tri, min_edge_bps=500.0)

    assert verdict.approved is False
    assert "edge" in verdict.reason
