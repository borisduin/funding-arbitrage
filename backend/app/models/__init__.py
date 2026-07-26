"""
SQLAlchemy 2.x async models + declarative base + async session factory.

Conventions:
    - All tables have `id` (UUID stored as string) + `created_at` + `updated_at`.
    - All money columns are `Numeric(precision, scale)` -- never float (rounding errors).
    - All timestamps are timezone-aware `DateTime(timezone=True)`.
    - All enums are Python `StrEnum` for forward compatibility with non-Python clients.

Tables (Fase 1 minimum viable):
    - Exchange: configured exchanges (ccxt id, display name, enabled flag).
    - Pair: trading pair metadata per exchange (symbol, base, quote, contract size).
    - Opportunity: detected arbitrage opportunities with funding snapshot.
    - Order: executed orders (live or paper).
    - Position: open positions (delta-neutral legs).
    - Trade: closed positions, materialized for history.

Reference: https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TypedDict

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _utcnow() -> datetime:
    """Timezone-aware UTC now."""
    return datetime.now(UTC)


def _uuid_str() -> str:
    """Random UUID as string (36 chars, no dashes alternative)."""
    return str(uuid.uuid4())


# ============================================================
# Enums
# ============================================================

class OpportunitySide(StrEnum):
    LONG = "long"          # we go long on this venue, paying funding
    SHORT = "short"        # we go short on this venue, earning funding


class OpportunityStatus(StrEnum):
    NEW = "new"             # detected, not yet acted upon
    EXPIRED = "expired"     # TTL elapsed
    EXECUTED = "executed"   # turned into orders
    REJECTED = "rejected"   # risk gate said no


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class OrderStatus(StrEnum):
    PENDING = "pending"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class PositionStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    LIQUIDATED = "liquidated"


# ============================================================
# Base
# ============================================================

class Base(DeclarativeBase):
    """Declarative base. All models inherit from this."""
    pass


class TimestampMixin:
    """Adds created_at + updated_at columns."""
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


# ============================================================
# Models
# ============================================================

class Exchange(TimestampMixin, Base):
    __tablename__ = "exchanges"
    __table_args__ = (UniqueConstraint("ccxt_id", name="uq_exchange_ccxt_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    ccxt_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Pair(TimestampMixin, Base):
    """Trading pair as listed by an exchange. Multiple per exchange."""
    __tablename__ = "pairs"
    __table_args__ = (
        UniqueConstraint("exchange_id", "symbol", name="uq_pair_exchange_symbol"),
        Index("ix_pair_base_quote", "base", "quote"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    exchange_id: Mapped[str] = mapped_column(ForeignKey("exchanges.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    base: Mapped[str] = mapped_column(String(16), nullable=False)
    quote: Mapped[str] = mapped_column(String(16), nullable=False)
    contract_size: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("1"))
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Opportunity(TimestampMixin, Base):
    """A funding-rate arbitrage opportunity detected by the scanner."""
    __tablename__ = "opportunities"
    __table_args__ = (
        Index("ix_opp_status_created", "status", "created_at"),
        Index("ix_opp_long_venue_short_venue", "long_venue", "short_venue"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    asset: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    long_venue: Mapped[str] = mapped_column(String(64), nullable=False)   # ccxt id where we LONG (pay funding)
    short_venue: Mapped[str] = mapped_column(String(64), nullable=False)  # ccxt id where we SHORT (earn funding)
    long_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    short_symbol: Mapped[str] = mapped_column(String(64), nullable=False)

    long_funding_rate: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    short_funding_rate: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    spread_pct: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    net_apr_pct: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    min_volume_usd: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)

    status: Mapped[OpportunityStatus] = mapped_column(
        String(16), default=OpportunityStatus.NEW, nullable=False, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(512), nullable=True)


class Order(TimestampMixin, Base):
    """An order placed on an exchange (live or paper)."""
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_order_status_exchange", "status", "exchange_id"),
        UniqueConstraint("client_order_id", name="uq_order_client_order_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    opportunity_id: Mapped[str | None] = mapped_column(
        ForeignKey("opportunities.id"), nullable=True
    )
    exchange_id: Mapped[str] = mapped_column(ForeignKey("exchanges.id"), nullable=False)
    pair_id: Mapped[str] = mapped_column(ForeignKey("pairs.id"), nullable=False)

    client_order_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    exchange_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)

    side: Mapped[OrderSide] = mapped_column(String(8), nullable=False)
    type: Mapped[OrderType] = mapped_column(String(8), nullable=False)
    status: Mapped[OrderStatus] = mapped_column(
        String(24), default=OrderStatus.PENDING, nullable=False
    )

    quantity: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)
    filled_quantity: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("0"))
    avg_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)
    fee_paid: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("0"))

    is_paper: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True)


class Position(TimestampMixin, Base):
    """An open delta-neutral position: long leg + short leg."""
    __tablename__ = "positions"
    __table_args__ = (
        Index("ix_position_status_opened", "status", "opened_at"),
        UniqueConstraint("opportunity_id", name="uq_position_opportunity"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    opportunity_id: Mapped[str] = mapped_column(
        ForeignKey("opportunities.id"), nullable=False
    )

    long_order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), nullable=False)
    short_order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), nullable=False)

    asset: Mapped[str] = mapped_column(String(32), nullable=False)
    long_venue: Mapped[str] = mapped_column(String(64), nullable=False)
    short_venue: Mapped[str] = mapped_column(String(64), nullable=False)

    quantity: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    entry_price_long: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    entry_price_short: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    current_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)

    funding_collected: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("0"))
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("0"))
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("0"))

    # Live funding accrual tracking (Fase 8.9 subphase 11). ``last_funding_accrued_at``
    # is bumped every time we add funding_collected, so the next accrual is
    # computed against elapsed wall-clock time rather than a 1h tick. ``funding_interval_hours``
    # defaults to 8 (the most common Binance USD-M cadence) but is overridden
    # by FundingService for each venue.
    funding_interval_hours: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 4), nullable=True,
    )
    last_funding_accrued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    status: Mapped[PositionStatus] = mapped_column(
        String(16), default=PositionStatus.OPEN, nullable=False
    )
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TriangularOpportunityStatus(StrEnum):
    """Status lifecycle of a detected triangular cycle (Fase 8.4).

    Mirrors OpportunityStatus for funding-spread opportunities but
    distinct because triangle lifecycle is sub-second (no funding
    interval context) and the only "expiry" is the next WS frame.
    """
    NEW = "new"             # detected and approved by the risk gate
    EXECUTED = "executed"   # TriangularExecutor placed all 3 legs
    REJECTED = "rejected"   # risk gate said no at execution time
    EXPIRED = "expired"     # supervisor cleaned up after staleness window


class TriangularCycleStatus(StrEnum):
    """Lifecycle of one executed cycle (Fase 9.3).

    Distinct from :class:`TriangularOpportunityStatus` because the
    cycle row records the *outcome* of an execution attempt (NEW ->
    EXECUTING -> FILLED | UNWOUND | REJECTED) whereas the opportunity
    row records the detection state.
    """
    NEW = "new"               # cycle detected, awaiting execution
    EXECUTING = "executing"   # at least 1 leg has been sent
    FILLED = "filled"         # all 3 legs filled, realized_pnl valid
    UNWOUND = "unwound"       # at least 1 leg filled, rest unwound
    REJECTED = "rejected"     # risk gate said no at execution time


# JSON shape for one leg inside TriangularCycle.legs JSONB column.
# Defined as a TypedDict so IDE/type-checker sees the contract.
class TriangularCycleLeg(TypedDict):
    """One leg of a cycle, serialized into the ``legs`` JSONB column.

    Stored as JSON (not a relational child table) because cycles are
    always exactly 3 legs and we never query individual legs; one
    round-trip keeps the dashboard endpoint fast and the schema
    flat. The id is deterministic (6hex tag + 12hex leg) so the
    same cycle rebuilt from the WS feed yields the same legs.
    """
    symbol: str
    side: str               # "buy" | "sell"
    quantity: str           # Decimal serialised as string (JSON has no Decimal)
    client_order_id: str    # tri-<6hex>-<12hex>, ties to the Order row


class TriangularCycle(TimestampMixin, Base):
    """One executed (or attempted) triangular cycle, identified by tag.

    Created by the executor when it begins walking the 3 legs. The
    3-leg cycle is the unit for: cycle-level PnL (sum of the 3 leg
    fills), risk manager bucket counts, and the /triangular-cycles
    dashboard endpoint grouping.

    ``legs`` is stored as JSONB (Postgres) / JSON (SQLite tests). It
    is *not* a relational child table because cycles always have
    exactly 3 legs and we never query individual legs. The trade-off
    is a single round-trip + flat schema over per-leg joins.
    """
    __tablename__ = "triangular_cycles"
    __table_args__ = (
        Index("ix_tri_cycle_venue_status", "venue", "status"),
        Index("ix_tri_cycle_status_filled_at", "status", "filled_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    tag: Mapped[str] = mapped_column(String(8), nullable=False, unique=True, index=True)
    venue: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[TriangularCycleStatus] = mapped_column(
        String(16), default=TriangularCycleStatus.NEW, nullable=False,
    )
    # JSONB on Postgres, JSON on SQLite. 3 leg dicts (see TriangularCycleLeg).
    legs: Mapped[list[TriangularCycleLeg]] = mapped_column(
        JSON, nullable=False, default=list,
    )
    total_quantity: Mapped[Decimal] = mapped_column(Numeric(38, 18), default=Decimal("0"))
    realized_pnl_usdt: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unwound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_paper: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class TriangularOpportunity(TimestampMixin, Base):
    """A profitable same-venue 3-leg cycle persisted for the dashboard.

    Created by :func:`app.services.tri_scanner.persist_and_publish`
    whenever a Triangle clears the risk gate. Consumed by
    ``GET /triangular-opportunities`` and ``/ws/triangular-opportunities``.

    ``legs`` are stored as 3 separate columns (leg0_symbol, leg1_symbol,
    leg2_symbol) rather than JSONB so SQL ``ORDER BY`` and ``WHERE``
    filters stay trivial and indexable. Frontend rebuilds the tuple on
    read.
    """
    __tablename__ = "triangular_opportunities"
    __table_args__ = (
        Index("ix_tri_opp_venue_status", "venue", "status"),
        Index("ix_tri_opp_status_detected", "status", "detected_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    venue: Mapped[str] = mapped_column(String(64), nullable=False)
    leg0_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    leg1_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    leg2_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    edge_bps: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    gross_edge_bps: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    suggested_size_usdt: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    status: Mapped[TriangularOpportunityStatus] = mapped_column(
        String(16), default=TriangularOpportunityStatus.NEW, nullable=False,
    )
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, index=True,
    )
    notes: Mapped[str | None] = mapped_column(String(512), nullable=True)


class Trade(TimestampMixin, Base):
    """Materialized closed position for historical analysis."""
    __tablename__ = "trades"
    __table_args__ = (
        Index("ix_trade_closed_at", "closed_at"),
        Index("ix_trade_asset_closed", "asset", "closed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    position_id: Mapped[str] = mapped_column(ForeignKey("positions.id"), nullable=False)

    asset: Mapped[str] = mapped_column(String(32), nullable=False)
    long_venue: Mapped[str] = mapped_column(String(64), nullable=False)
    short_venue: Mapped[str] = mapped_column(String(64), nullable=False)

    quantity: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    entry_spread_pct: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    exit_spread_pct: Mapped[Decimal | None] = mapped_column(Numeric(20, 10), nullable=True)

    funding_collected: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    fees_paid: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)

    hold_duration_hours: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    closed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    is_paper: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    close_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


# ============================================================
# AppSettings (configurable runtime knobs backed by Postgres / SQLite)
# ============================================================
#
# Design (see docs/ROADMAP.md Fase "settings in DB"):
#   - Generic key/value store seeded with the runtime knobs that need
#     hot-reload (triangular fee/min-edge/interval, DRY_RUN, risk limits).
#   - Each row has a ``value_type`` so the SettingsService can validate
#     writes before persisting (``int``, ``float``, ``bool``, ``string``,
#     ``list``, ``json``).
#   - ``category`` groups rows for the API (``?category=triangular``).
#   - ``is_sensitive`` marks secrets so the API masks them.
#   - ``version`` is optimistic-locking; a stale update returns 409.
#
# Writes are NOT done via the pydantic ``Settings`` singleton -- the
# scanner and the executor do an explicit ``SettingsService.get(...)``
# each iteration. This keeps the override handoff bounded: env vars
# seed the rows, runtime overrides the env.

class AppSettingCategory(StrEnum):
    SYSTEM = "system"          # DRY_RUN, LOG_LEVEL, ENABLED_EXCHANGES
    TRIANGULAR = "triangular"  # TRIANGULAR_FEE_BPS, MIN_EDGE, INTERVAL, etc.
    FUNDING = "funding"        # SCANNER_*, MAX_TRADES_PER_DAY, etc.
    RISK = "risk"              # MAX_DRAWDOWN_PCT, MAX_DAILY_LOSS_PCT, etc.
    MONITOR = "monitor"        # MONITOR_MAX_HOLD_HOURS, MONITOR_ATR_*_MULT, etc.


class AppSettingValueType(StrEnum):
    """Coercion / validation type for an AppSetting row.

    ``list`` is stored as ``JSON`` and parsed into a Python list;
    ``json`` is opaque JSON the caller defines.
    """
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    STRING = "string"
    LIST = "list"
    JSON = "json"


class AppSetting(TimestampMixin, Base):
    """One runtime-configurable knob.

    ``key`` is unique. ``value_json`` is the string serialised form (for
    scalar types) or the JSON object itself (for ``list`` / ``json``).
    Writes go through :class:`app.services.settings_service.SettingsService`
    which validates, bumps ``version``, and writes an
    :class:`AppSettingHistory` audit row.
    """
    __tablename__ = "app_settings"
    __table_args__ = (
        Index("ix_app_settings_category", "category"),
        Index("ix_app_settings_updated_at", "updated_at"),
    )

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[object] = mapped_column(JSON, nullable=False)
    value_type: Mapped[AppSettingValueType] = mapped_column(
        String(16), default=AppSettingValueType.STRING, nullable=False,
    )
    category: Mapped[AppSettingCategory] = mapped_column(
        String(32), default=AppSettingCategory.SYSTEM, nullable=False,
    )
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    version: Mapped[int] = mapped_column(default=0, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class AppSettingHistory(TimestampMixin, Base):
    """Audit row recording one update to an :class:`AppSetting`.

    Written transactionally with the parent update. Captures old + new
    value, the actor (operator username / "system"), and an optional
    human reason. ``created_at`` doubles as ``changed_at``.
    """
    __tablename__ = "app_settings_history"
    __table_args__ = (
        Index("ix_app_settings_history_key", "key"),
        Index("ix_app_settings_history_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    old_value_json: Mapped[object | None] = mapped_column(JSON, nullable=True)
    new_value_json: Mapped[object] = mapped_column(JSON, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), default="system", nullable=False)
    reason: Mapped[str | None] = mapped_column(String(512), nullable=True)


# ============================================================
# Risk state (Fase 8.6.C)
# ============================================================
#
# Single-row table holding the live RiskManager counters (equity,
# peak, daily PnL, consecutive losses, entries-per-funding, ...).
# The daemon reads this on startup, mutates it on every trade close
# or funding entry, and persists each change so a reboot resumes
# exactly where it left off.
#
# Idempotent bootstrap: the row with id=1 is created on first read
# if absent (see :class:`app.services.risk_state_repository.RiskStateRepository.create`).

class RiskStateRow(TimestampMixin, Base):
    """One row, id=1. Mutable live risk counters, persisted across restarts."""
    __tablename__ = "risk_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # EquityState
    current_equity: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    peak_equity: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    # DailyRiskState (persisted so we resume mid-day across restarts)
    pnl_pct_today: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=Decimal("0"), nullable=False)
    trades_today: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    entries_this_funding_interval: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consecutive_losses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_funding_interval_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # UTC date this row's per-day counters belong to. The repository
    # compares against ``datetime.now(UTC).date()`` and triggers a
    # daily reset when they differ.
    today: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    # Optimistic locking: every update bumps this. Concurrent writers
    # see a stale version and retry via the repository.
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


# ============================================================
# Triangular scanner control state (Fase 8.7 -- manual trigger)
# ============================================================
#
# Single-row table that lets the dashboard poke the daemon to run
# an extra iteration without restarting it. The daemon polls
# ``run_now_requested_at`` once per loop iteration (cheap: one indexed
# SELECT) and fires ``scan_tri_once(stream)`` when the column has
# been bumped past the last processed timestamp.
#
# Lifecycle:
#   - Created on app startup (``bootstrap_default_control_row`` writes
#     ``id=1`` if it doesn't exist; idempotent).
#   - Updated by the REST endpoint ``POST /triangular/run-now``.
#   - Read + updated by the daemon in its loop body.


class TriangularScannerControl(Base):
    """Singleton control row for the triangular scanner daemon.

    Always exactly one row with ``id=1``. The daemon uses
    ``run_now_requested_at`` as a manual-trigger signal; the dashboard
    reads ``last_iteration_at`` + ``iteration_count`` to compute the
    countdown badge.
    """
    __tablename__ = "tri_scanner_control"
    __table_args__ = (
        # One-row table: enforce via the id primary key + an explicit
        # SELECT-after-INSERT in bootstrap.
        Index("ix_tri_scanner_control_run_now", "run_now_requested_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    run_now_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_iteration_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_iteration_status: Mapped[str] = mapped_column(
        String(32), default="never", nullable=False,
    )
    iteration_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False,
    )
    triangles_published_total: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False,
    )
    last_triangles_published: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False,
    )


# ============================================================
# Engine + session factory
# ============================================================

class Database:
    """Lazy async engine + session factory. One per process."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            self._engine = create_async_engine(
                self._url,
                echo=False,
                pool_size=5,
                max_overflow=10,
                pool_pre_ping=True,
            )
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        if self._session_factory is None:
            self._session_factory = async_sessionmaker(
                self.engine,
                expire_on_commit=False,
                class_=AsyncSession,
            )
        return self._session_factory

    async def dispose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None


# Module-level singleton, configured lazily on first call to `db.session_factory`.
_db: Database | None = None


def _get_db() -> Database:
    global _db
    if _db is None:
        # Import here to avoid circular import.
        from app.core.config import settings
        _db = Database(settings.DATABASE_URL)
    return _db


class _DBProxy:
    """Proxy so callers can write `db.session_factory()` and `db.dispose()`."""

    @property
    def engine(self) -> AsyncEngine:
        return _get_db().engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return _get_db().session_factory

    async def dispose(self) -> None:
        if _db is not None:
            await _db.dispose()


db = _DBProxy()


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency. Yields an AsyncSession, commits on success, rolls back on error."""
    async with db.session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


__all__ = [
    # Enums
    "OpportunitySide", "OpportunityStatus",
    "TriangularOpportunityStatus", "TriangularCycleStatus",
    "OrderSide", "OrderType",
    "OrderStatus", "PositionStatus",
    "AppSettingCategory", "AppSettingValueType",
    # TypedDict
    "TriangularCycleLeg",
    # Models
    "Base", "Exchange", "Pair", "Opportunity",
    "TriangularOpportunity", "TriangularCycle",
    "Order", "Position", "Trade",
    "AppSetting", "AppSettingHistory",
    "TriangularScannerControl",
    # Database
    "db", "get_session",
]  # noqa: F401

