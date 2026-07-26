"""pytest configuration: shared fixtures for the unit suite.

This conftest hosts fixtures that are common to multiple test modules.
The risk-state repository tests have their own scoped setup; see
``test_risk_state_repository.py``.
"""

from __future__ import annotations

import pytest

# Re-export the legacy ``snapshot`` helper that several test files
# import via ``from tests.unit.conftest import snapshot``. The function
# builds a FundingSnapshot with sane defaults for arbitrage tests.
from app.core.models import FundingSnapshot
from app.core.scan_config import ScanConfig


def snapshot(
    venue: str,
    *,
    apr: float,
    base: str = "BTC",
    settle: str = "USDT",
    quote_volume: float = 2_000_000.0,
    symbol_override: str | None = None,
) -> FundingSnapshot:
    """Build a FundingSnapshot with sensible defaults for arbitrage tests.

    ``base`` lets callers construct snapshots for non-BTC assets; the
    symbol is derived as ``{base}/{settle}:{settle}`` unless an
    explicit ``symbol_override`` is provided (needed when a venue
    publishes the same base under a non-default symbol, e.g. some
    exchanges normalise 1000PEPE to PEPE differently).

    ``quote_volume`` defaults to 2M USDT -- above the typical scanner
    ``min_volume=1M`` floor so tests don't have to pass it explicitly.
    Tests that need to exercise the volume filter pass a low value
    (e.g. ``quote_volume=500.0``) and a config with the desired
    ``min_volume`` set explicitly.
    """
    symbol = symbol_override if symbol_override is not None else f"{base}/{settle}:{settle}"
    return FundingSnapshot(
        exchange=venue,
        base=base,
        symbol=symbol,
        settle=settle,
        funding_rate=apr / 100.0 / 365.0,
        interval_hours=8,
        apr=apr,
        quote_volume=quote_volume,
    )


@pytest.fixture
def config() -> ScanConfig:
    """A ScanConfig with sane defaults for unit tests.

    ``min_volume=0.0`` so liquidity filtering is opt-in per test
    (the dedicated volume tests set it explicitly). This matches the
    pre-existing behaviour of these tests: they care about spread and
    grouping, not about volume floors.
    """
    return ScanConfig(
        min_spread=5.0,
        max_spread=100.0,
        min_volume=0.0,
        holding_days=30,
    )


__all__ = ["snapshot", "config"]
