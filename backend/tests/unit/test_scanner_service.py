"""Regression tests for the async scanner service boundary."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.services.scanner as scanner_service


@pytest.mark.asyncio
async def test_scan_once_accepts_synchronous_core_scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    core_opportunity = SimpleNamespace(
        base="BTC",
        long_settle="USDT",
        short_settle="USDT",
        long_exchange="okx",
        short_exchange="bybit",
        long_apr=5.0,
        short_apr=45.0,
        gross_apr=40.0,
        net_apr=35.0,
        min_quote_volume=5_000_000.0,
        interval_hours=8,
    )
    scan_result = SimpleNamespace(
        opportunities=(core_opportunity,),
        snapshots=(),
        scanned_exchanges=("okx", "bybit"),
        failed_exchanges=(),
        duration_seconds=0.01,
    )
    persisted = []

    monkeypatch.setattr(scanner_service, "core_scan", lambda config: scan_result)
    monkeypatch.setattr(scanner_service.aioredis, "from_url", lambda *args, **kwargs: None)

    async def capture_persisted(opportunity, redis_client) -> None:
        persisted.append(opportunity)

    monkeypatch.setattr(scanner_service, "persist_and_publish", capture_persisted)

    # Skip the live entry-filter chain so the test exercises only the
    # service boundary. The filter chain itself has its own dedicated
    # tests in tests/unit/test_signal_filters.py.
    async def fake_filter(shortlist):
        return ([(o, "SHORT", ["mocked"]) for o in shortlist], [])

    monkeypatch.setattr(scanner_service, "_filter_shortlist", fake_filter)

    count = await scanner_service.scan_once()

    assert count == 1
    assert len(persisted) == 1
    assert persisted[0].asset == "BTC"


@pytest.mark.asyncio
async def test_scan_once_persists_only_filtered_opportunities(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opportunities rejected by the filter chain are NOT persisted."""
    good = SimpleNamespace(
        base="BTC",
        long_settle="USDT",
        short_settle="USDT",
        long_exchange="okx",
        short_exchange="bybit",
        long_apr=5.0,
        short_apr=45.0,
        gross_apr=40.0,
        net_apr=35.0,
        min_quote_volume=5_000_000.0,
        interval_hours=8,
    )
    bad = SimpleNamespace(
        base="ETH",
        long_settle="USDT",
        short_settle="USDT",
        long_exchange="okx",
        short_exchange="bybit",
        long_apr=10.0,
        short_apr=10.05,
        gross_apr=0.05,
        net_apr=-0.05,
        min_quote_volume=5_000_000.0,
        interval_hours=8,
    )
    scan_result = SimpleNamespace(
        opportunities=(good, bad),
        snapshots=(),
        scanned_exchanges=("okx", "bybit"),
        failed_exchanges=(),
        duration_seconds=0.01,
    )

    monkeypatch.setattr(scanner_service, "core_scan", lambda config: scan_result)
    monkeypatch.setattr(scanner_service.aioredis, "from_url", lambda *args, **kwargs: None)

    persisted = []

    async def capture_persisted(opportunity, redis_client) -> None:
        persisted.append(opportunity)

    monkeypatch.setattr(scanner_service, "persist_and_publish", capture_persisted)

    async def fake_filter(shortlist):
        accepted = [(o, "SHORT", ["ok"]) for o in shortlist if o.base == "BTC"]
        rejected = [(o, ["funding_not_extreme"]) for o in shortlist if o.base == "ETH"]
        return (accepted, rejected)

    monkeypatch.setattr(scanner_service, "_filter_shortlist", fake_filter)

    count = await scanner_service.scan_once()

    assert count == 1
    assert len(persisted) == 1
    assert persisted[0].asset == "BTC"
