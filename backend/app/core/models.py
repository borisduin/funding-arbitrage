"""Immutable domain models shared across the scanner.

All models are frozen dataclasses: transformations return new instances rather
than mutating in place.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from . import fees as fee_math


@dataclass(frozen=True, slots=True)
class FundingSnapshot:
    """A single venue's current funding picture for one base asset."""

    exchange: str
    base: str            # normalised asset, e.g. "BTC"
    symbol: str          # venue-native symbol, e.g. "BTC/USDT:USDT"
    settle: str          # settlement currency, e.g. "USDT" / "USDC" / "USD"
    funding_rate: float  # rate for a single interval (fraction)
    interval_hours: int
    apr: float           # annualised funding rate (%)
    quote_volume: float  # 24h quote volume (USD-ish), 0.0 if unknown


@dataclass(frozen=True)
class Opportunity:
    """A delta-neutral funding spread between two venues for one asset.

    Convention: you go **long** the lower-APR leg (you pay less / receive more
    of the negative funding) and **short** the higher-APR leg, capturing
    ``short_apr - long_apr`` before costs.

    Note: ``slots=False`` (the default) is required because the entry-filter
    chain (Fase 8.6.A) attaches ``interval_hours`` via attribute assignment in
    the scanner service when the dataclass is reconstructed from
    ``FundingSnapshot`` data that carries interval info per leg.
    """

    base: str
    long_exchange: str
    short_exchange: str
    long_apr: float
    short_apr: float
    long_settle: str
    short_settle: str
    gross_apr: float          # short_apr - long_apr, always >= 0
    min_quote_volume: float   # thinner of the two legs (binding liquidity)
    round_trip_cost_pct: float
    net_apr: float
    break_even_days: float
    # Funding cadence in hours for the target leg (the one we are short).
    # Used by ``signal_filters.compute_mins_to_funding`` to decide whether
    # we are inside the entry window. Default 8 (matches Binance/Bybit/OKX);
    # Hyperliquid/Kraken are 1h. Populated from the FundingSnapshot used
    # to build the Opportunity.
    interval_hours: int = 8

    @property
    def cross_settle(self) -> bool:
        """True when the two legs settle in different currencies (extra basis risk)."""
        return self.long_settle != self.short_settle

    @classmethod
    def from_pair(
        cls,
        a: FundingSnapshot,
        b: FundingSnapshot,
        *,
        holding_days: float,
        use_maker: bool = False,
        fee_table: dict[str, fee_math.FeeSchedule] | None = None,
    ) -> Opportunity:
        """Build an opportunity from two snapshots of the same base asset."""
        if a.base != b.base:
            raise ValueError(f"Cannot pair different assets: {a.base} vs {b.base}")

        long_leg, short_leg = (a, b) if a.apr <= b.apr else (b, a)
        gross_apr = short_leg.apr - long_leg.apr

        cost_pct = fee_math.round_trip_cost_pct(
            long_leg.exchange,
            short_leg.exchange,
            use_maker=use_maker,
            fees=fee_table,
        )
        return cls(
            base=a.base,
            long_exchange=long_leg.exchange,
            short_exchange=short_leg.exchange,
            long_apr=long_leg.apr,
            short_apr=short_leg.apr,
            long_settle=long_leg.settle,
            short_settle=short_leg.settle,
            gross_apr=gross_apr,
            min_quote_volume=min(long_leg.quote_volume, short_leg.quote_volume),
            round_trip_cost_pct=cost_pct,
            net_apr=fee_math.net_apr(gross_apr, cost_pct, holding_days),
            break_even_days=fee_math.break_even_days(gross_apr, cost_pct),
            interval_hours=int(short_leg.interval_hours),
        )


@dataclass(frozen=True, slots=True)
class ScanResult:
    """The outcome of one scan: opportunities plus provenance metadata."""

    opportunities: tuple[Opportunity, ...]
    snapshots: tuple[FundingSnapshot, ...]
    scanned_exchanges: tuple[str, ...]
    failed_exchanges: tuple[str, ...] = field(default_factory=tuple)
    duration_seconds: float = 0.0

    @property
    def asset_count(self) -> int:
        return len({s.base for s in self.snapshots})


# ---------------------------------------------------------------------------
# Triangular arbitrage (Fase 8.0) - added 2026-07-18
#
# These models are deliberately separate from the cross-exchange funding
# models above: different signal source (orderbook inefficiency), different
# latency budget (sub-second vs minutes), different lifecycle. They live in
# the same module because they share no state and reading them is convenient.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TopOfBook:
    """A snapshot of one venue's orderbook state for the symbols we watch.

    The detector expects one TopOfBook per venue. Multi-venue cycles are
    out of scope (Fase 9+) because execution cannot be atomic across
    exchanges; the unwinder can't reconcile fills from two different
    matching engines.
    """
    venue: str
    # symbol -> (bid, ask). Both are Decimal to match the fee module and
    # to avoid float rounding on the edge formula.
    book: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Triangle:
    """A profitable same-venue 3-leg cycle.

    ``legs`` is a tuple of three ccxt symbols that form a closed loop
    on the same venue: each pair (A/B, B/C, C/A) is in ``universe`` and
    all three are quoted by the same venue. Implementation may emit the
    legs in any order; downstream execution in Fase 8.3 walks them in
    the direction consistent with the edge.
    """
    venue: str
    legs: tuple[str, str, str]
    # Gross edge in basis points (cycle_ratio - 1) * 10_000, before fee.
    gross_edge_bps: float
    # Net edge after fee_bps. Always positive (filter check).
    edge_bps: float
    # Convenience field for downstream sizing (Fase 8.3). Naive for now:
    # ~10k USDT cycle size at 1% min top-of-book depth. Future: read
    # depth from a full L2 TopOfBook, not just L1.
    suggested_size_usdt: Decimal
