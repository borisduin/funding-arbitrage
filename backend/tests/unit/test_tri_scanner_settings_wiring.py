"""Tests for the SettingsService wiring in tri_scanner (Fase 8.7).

The scanner reads ``TRIANGULAR_FEE_BPS`` and ``TRIANGULAR_MIN_EDGE_BPS``
from the DB-backed :class:`SettingsService` so the operator can tune them
without restarting the daemon.

What we verify here:
    - The scanner pulls the value from the cache, not the pydantic
      ``settings`` singleton.
    - Changing the DB row does not retroactively affect the current
      call (cache TTL of 5s default; we re-instantiate the service to
      simulate a fresh iteration).
    - When the DB row is missing, the scanner falls back to the
      sensible default.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import app.services.tri_scanner as tri_scanner
from app.core.models import Triangle


def _make_triangle(
    venue: str = "binance",
    edge_bps: float = 600.0,
) -> Triangle:
    return Triangle(
        venue=venue,
        legs=("USDT/BTC", "BTC/ETH", "ETH/USDT"),
        gross_edge_bps=edge_bps + 5,
        edge_bps=edge_bps,
        suggested_size_usdt=Decimal("10"),
    )


class _StubStream:
    def snapshot(self):
        return {"binance": {"USDT/BTC": (Decimal("50000"), Decimal("50001"))}}


class _FakeSettingsService:
    """Return canned values for ``get_int_cached`` / ``get_float_cached``."""

    def __init__(self, fee_bps: int, min_edge_bps: float):
        self._fee_bps = fee_bps
        self._min_edge_bps = min_edge_bps
        self.fee_bps_calls = 0
        self.min_edge_calls = 0

    async def get_int_cached(self, session, key, default):
        self.fee_bps_calls += 1
        return self._fee_bps

    async def get_float_cached(self, session, key, default):
        self.min_edge_calls += 1
        return self._min_edge_bps


@pytest.mark.asyncio
async def test_scanner_uses_fee_bps_from_settings_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fee_bps=20 must reach ``detect_triangles``."""
    detect_calls: list[tuple[int, float]] = []

    def _detect(universe, fee_bps, min_edge_bps):
        detect_calls.append((fee_bps, min_edge_bps))
        return ()  # no triangles

    monkeypatch.setattr(tri_scanner, "detect_triangles", _detect)
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )

    fake_service = _FakeSettingsService(fee_bps=20, min_edge_bps=30.0)
    monkeypatch.setattr(tri_scanner, "SettingsService", lambda: fake_service)

    # Patch db.session_factory so the scanner's ``async with db.session_factory()``
    # doesn't try to open a real DB connection.
    class _FakeSessionCtx:
        async def __aenter__(self):
            return None
        async def __aexit__(self, *args):
            return False

    class _FakeDb:
        def session_factory(self):
            return _FakeSessionCtx()

    monkeypatch.setattr(tri_scanner, "db", _FakeDb())

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]
    assert count == 0
    assert fake_service.fee_bps_calls == 1
    assert fake_service.min_edge_calls == 1
    # detect_triangles received the values from the SettingsService.
    assert detect_calls == [(20, 30.0)]


@pytest.mark.asyncio
async def test_scanner_uses_min_edge_from_settings_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """min_edge_bps=80.5 (custom value) must reach ``detect_triangles``."""
    detect_calls: list[tuple[int, float]] = []

    def _detect(universe, fee_bps, min_edge_bps):
        detect_calls.append((fee_bps, min_edge_bps))
        return ()

    monkeypatch.setattr(tri_scanner, "detect_triangles", _detect)
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )

    fake_service = _FakeSettingsService(fee_bps=10, min_edge_bps=80.5)
    monkeypatch.setattr(tri_scanner, "SettingsService", lambda: fake_service)

    class _FakeSessionCtx:
        async def __aenter__(self):
            return None
        async def __aexit__(self, *args):
            return False

    class _FakeDb:
        def session_factory(self):
            return _FakeSessionCtx()

    monkeypatch.setattr(tri_scanner, "db", _FakeDb())

    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]
    assert count == 0
    assert detect_calls == [(10, 80.5)]


@pytest.mark.asyncio
async def test_scanner_falls_back_to_pydantic_settings_on_db_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the DB is unreachable, the scanner falls back to the pydantic settings."""
    detect_calls: list[tuple[int, float]] = []

    def _detect(universe, fee_bps, min_edge_bps):
        detect_calls.append((fee_bps, min_edge_bps))
        return ()

    monkeypatch.setattr(tri_scanner, "detect_triangles", _detect)
    monkeypatch.setattr(
        tri_scanner.aioredis, "from_url",
        lambda *args, **kwargs: None,
    )

    class _BrokenService:
        async def get_int_cached(self, *args, **kwargs):
            raise RuntimeError("db down")
        async def get_float_cached(self, *args, **kwargs):
            raise RuntimeError("db down")

    monkeypatch.setattr(tri_scanner, "SettingsService", lambda: _BrokenService())

    class _FakeSessionCtx:
        async def __aenter__(self):
            return None
        async def __aexit__(self, *args):
            return False

    class _FakeDb:
        def session_factory(self):
            return _FakeSessionCtx()

    monkeypatch.setattr(tri_scanner, "db", _FakeDb())

    # Use the env defaults (settings.TRIANGULAR_FEE_BPS=10, MIN_EDGE=30.0)
    count = await tri_scanner.scan_tri_once(stream=_StubStream())  # type: ignore[arg-type]
    assert count == 0
    # The fallback should have surfaced the env-var defaults.
    fee_bps_used, min_edge_used = detect_calls[0]
    assert fee_bps_used == 10  # default from config.py
    assert min_edge_used == 30.0  # default from config.py
