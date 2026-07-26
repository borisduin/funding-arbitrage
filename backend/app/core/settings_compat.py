"""
Adapter between :mod:`app.core.config` (Pydantic Settings, deployment
knobs) and :class:`app.core.scan_config.ScanConfig` (CryptoFundingArb
frozen dataclass, in-memory scan knobs).

CryptoFundingArb's scanner expects a pure dataclass with no I/O or
environment lookup -- that's what makes it testable in isolation. Our
deployment, on the other hand, wants environment-driven configuration
(.env / env vars) with validation. The adapter bridges the two: at
runtime we read Pydantic settings once, build a :class:`ScanConfig`
frozen dataclass from them, and hand it to the scanner.

The mapping is intentionally explicit (no automatic attribute copying)
so that adding a new field to ScanConfig triggers a clear review here
rather than silent drift.

NOTE on exchange id names:
    CryptoFundingArb's DEFAULT_EXCHANGES uses the older ccxt ids
    ("kucoinfutures", "krakenfutures"). Our settings default uses the
    modern unified ids ("kucoin", "kraken") that ccxt 4.x ships with.
    The scanner's :class:`ExchangeClient` accepts either, so the values
    pass through unchanged. If a venue fails to construct, the scanner
    logs and degrades gracefully (see :func:`app.core.scanner._connect`).
"""

from __future__ import annotations

from app.core.config import settings
from app.core.scan_config import ScanConfig


def build_scan_config() -> ScanConfig:
    """Build a CryptoFundingArb :class:`ScanConfig` from the live Pydantic settings.

    Returns a fresh, frozen dataclass instance on every call. Safe to call
    from inside the async scanner loop; the cost is one dataclass
    instantiation which is negligible.
    """
    return ScanConfig(
        exchanges=tuple(settings.exchange_list),
        min_spread=float(settings.SCANNER_MIN_SPREAD_PCT),
        max_spread=None,  # future: env override
        min_volume=float(settings.SCANNER_MIN_VOLUME_USD),
        holding_days=float(settings.SCANNER_HOLDING_DAYS),
        top_n=15,  # future: env override
        use_maker_fees=False,  # taker (conservative) by default
    )


__all__ = ["build_scan_config"]
