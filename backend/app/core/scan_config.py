"""
Static configuration for the funding-rate arbitrage scanner.

Fase 2 (port of crypto-funding-arb/src/src/fundingarb/config.py).

Everything here is a plain constant or frozen dataclass so it can be imported
without side effects and safely shared across modules. This module is the
SSOT (single source of truth) for the in-memory scan knobs consumed by
``app.core.scanner.scan``. The Pydantic Settings layer (``app.core.config``)
only describes deployment values (DB URLs, secrets, env-driven flags). The
bridge between the two lives in ``app.core.settings_compat.build_scan_config``.

Keeping this independent from ``config.py`` is intentional: the scanner core
must remain pure-Python, importable from tests, and free of any Pydantic /
.env / Redis / Postgres side effects.
"""

from __future__ import annotations

from dataclasses import dataclass

# Exchanges scanned by default. Each must be a valid ccxt exchange id.
DEFAULT_EXCHANGES: tuple[str, ...] = (
    "binanceusdm",
    "bybit",
    "okx",
    "kucoinfutures",
    "krakenfutures",
    "hyperliquid",
)

# Fallback funding interval (hours) used only when an exchange does not report
# one for a market. Perpetual funding is charged on a fixed cadence that varies
# by venue, so annualisation depends on getting this right.
DEFAULT_INTERVAL_HOURS: dict[str, int] = {
    "binanceusdm": 8,
    "bybit": 8,
    "okx": 8,
    "kucoinfutures": 8,
    "krakenfutures": 1,
    "hyperliquid": 1,
}

HOURS_PER_YEAR: int = 24 * 365


@dataclass(frozen=True, slots=True)
class ScanConfig:
    """User-tunable knobs for a single scan.

    Immutable: build a new instance rather than mutating an existing one.
    """

    exchanges: tuple[str, ...] = DEFAULT_EXCHANGES
    min_spread: float = 5.0          # minimum gross APR spread (%) to report
    max_spread: float | None = None  # optional cap to exclude ephemeral spikes
    min_volume: float = 1_000_000.0  # minimum 24h quote volume (USD) per leg
    holding_days: float = 30.0       # assumed holding period for net-APR math
    top_n: int = 15                  # rows to display / plot
    use_maker_fees: bool = False     # taker (conservative) by default

    def __post_init__(self) -> None:
        if not self.exchanges:
            raise ValueError("At least one exchange must be configured.")
        if self.holding_days <= 0:
            raise ValueError("holding_days must be positive.")
        if self.top_n <= 0:
            raise ValueError("top_n must be positive.")
        if self.min_volume < 0:
            raise ValueError("min_volume cannot be negative.")
        if self.max_spread is not None and self.max_spread <= self.min_spread:
            raise ValueError("max_spread must be greater than min_spread.")


__all__ = [
    "DEFAULT_EXCHANGES",
    "DEFAULT_INTERVAL_HOURS",
    "HOURS_PER_YEAR",
    "ScanConfig",
]
