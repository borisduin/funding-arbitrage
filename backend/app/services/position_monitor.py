"""Position monitor for the funding-rate arbitrage strategy (Fase 8.6.B).

The monitor evaluates each OPEN position on a tick and decides whether
to close it. Decisions are made by ``evaluate_position`` (pure function)
which returns a ``MonitorDecision`` carrying the close reason, this-tick
funding accrual, and hold duration. The actual close + Trade
materialization is delegated to :class:`app.services.reconciler.Reconciler`.

Five exit triggers (priority order, first wins):

    1. STOP_LOSS       — funding_collected <= -0.8 × ATR(15m) × qty.
    2. TAKE_PROFIT     — funding_collected >=  0.4 × ATR(15m) × qty.
    3. SPREAD_NORMALISED — live cross-venue basis < entry_spread × ratio.
    4. MAX_HOLD        — open > max_hold_hours (safety net).

A funding accrual model is included so the monitor can update
``funding_collected`` between closes: each tick it adds
``(current_funding_short - current_funding_long) × notional × tick_hours / 8``
to the position's running total.

The monitor is I/O-free: callers wire mark-price, funding-rate, and
ATR providers via ``MonitorContext``. Production wiring lives in the
scanner service loop.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

import structlog

from app.models import db

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Enums and dataclasses
# ---------------------------------------------------------------------------

class CloseReason(StrEnum):
    """Tag emitted when a position is closed by the monitor."""

    STOP_LOSS = "stop_loss"
    TAKE_PROFIT = "take_profit"
    SPREAD_NORMALISED = "spread_normalised"
    MAX_HOLD = "max_hold"


@dataclass(frozen=True)
class MonitorConfig:
    """Tunable knobs for the position monitor."""

    # Maximum holding period (hours) before the safety-net close fires.
    max_hold_hours: float = 168.0  # 7 days
    # If live cross-venue basis / entry_spread < this, the spread has
    # normalised and there is no more arb to capture.
    spread_normalised_ratio: float = 0.5
    # ATR multipliers for SL / TP. Mirrors RiskManager defaults so the
    # risk gate and the monitor agree on the same scale.
    atr_sl_multiplier: float = 0.8
    atr_tp_multiplier: float = 0.4


# (venue, symbol) -> Decimal mark price, or None on transient failure.
MarkProvider = Callable[[str, str], float | None]

# (venue, symbol) -> funding rate per 8h interval (fraction), or None.
FundingRateProvider = Callable[[str, str], float | None]

# asset -> ATR(15m) in quote currency, or None.
AtrProvider = Callable[[str], float | None]


@dataclass(frozen=True)
class MonitorContext:
    """All the I/O the monitor needs.

    Providers are typed as plain callables so tests can swap them for
    in-memory mocks. Production wiring reads from MarkPriceService +
    FundingSnapshot cache.
    """

    get_marks: MarkProvider
    get_funding_rates: FundingRateProvider
    get_atr_15m: AtrProvider
    config: MonitorConfig = MonitorConfig()


@dataclass(frozen=True)
class PositionState:
    """A snapshot of one OPEN position in the monitor's input format.

    Decoupled from the SQLAlchemy ORM row so the monitor can be tested
    without a DB session. Production code converts the row to this shape.
    """

    id: str
    asset: str
    long_venue: str
    short_venue: str
    long_symbol: str
    short_symbol: str
    quantity: Decimal
    entry_price_long: Decimal
    entry_price_short: Decimal
    entry_spread_pct: float
    funding_collected: Decimal
    opened_at: datetime


@dataclass(frozen=True)
class MonitorDecision:
    """Outcome of evaluating one position.

    ``close=False`` means "hold". ``close=True`` means "close NOW, the
    reason field tells you why". ``funding_collected_this_tick`` is the
    accrual since the last evaluation; the caller (Reconciler path) can
    decide whether to persist it before the close.
    """

    close: bool
    reason: CloseReason | None = None
    funding_collected_this_tick: Decimal = Decimal("0")
    hold_duration_hours: float = 0.0
    exit_spread_pct: float | None = None


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _cross_venue_basis(mark_long: float, mark_short: float) -> float:
    """|mark_short - mark_long| / mark_long. Same convention as signal_filters."""
    if mark_long <= 0:
        return float("inf")
    return abs(mark_short - mark_long) / mark_long


def _extract_mark(raw: float | tuple[float, float] | None) -> float | None:
    """Coerce the MarkPriceService output shape into a single float.

    The live provider bundle returns ``(mark, reference_price)`` tuples so the
    dashboard can show both. The monitor only needs the primary mark price.
    For tests / mocks that return a bare float, the value passes through.
    """
    if raw is None:
        return None
    if isinstance(raw, tuple):
        return float(raw[0]) if raw[0] else None
    return float(raw)


def _funding_accrual(
    funding_long: float,
    funding_short: float,
    notional: Decimal,
    tick_hours: float,
    interval_hours: float = 8.0,
) -> Decimal:
    """Net funding this tick for a delta-neutral position.

    Funding-arb cross-exchange: we PAY funding on the long leg (we are long)
    and RECEIVE funding on the short leg (we are short). Net per interval
    is (funding_short - funding_long) × notional. Spread over a tick of
    ``tick_hours`` hours within an ``interval_hours`` funding cycle.

    Returns Decimal for NUMERIC(38,18) compatibility with persisted rows.
    """
    if notional <= 0 or tick_hours <= 0:
        return Decimal("0")
    interval_rate = tick_hours / interval_hours
    net_fraction = (funding_short - funding_long) * interval_rate
    return Decimal(str(net_fraction)) * notional


# ---------------------------------------------------------------------------
# Per-position evaluation
# ---------------------------------------------------------------------------

def evaluate_position(
    pos: PositionState,
    ctx: MonitorContext,
    tick_hours: float = 1.0,
    now: datetime | None = None,
) -> MonitorDecision:
    """Decide whether to close ``pos`` and accumulate this tick's funding.

    Args:
        pos: the open position snapshot.
        ctx: provider bundle for marks, funding rates, and ATR.
        tick_hours: hours of wall-clock time elapsed since the last
            evaluation. Default 1.0 matches the 1h poll cadence.
        now: optional override for the current time (used by tests to
            avoid relying on ``datetime.now()``).
    """
    now = now or datetime.now(UTC)

    # ---- Funding accrual for this tick ----
    long_funding = ctx.get_funding_rates(pos.long_venue, pos.long_symbol) or 0.0
    short_funding = ctx.get_funding_rates(pos.short_venue, pos.short_symbol) or 0.0
    # notional = quantity × entry_price (single-leg notional; both legs
    # are the same quantity and roughly the same price at entry).
    notional = pos.quantity * Decimal(str(pos.entry_price_long))
    accrual = _funding_accrual(
        funding_long=long_funding,
        funding_short=short_funding,
        notional=notional,
        tick_hours=tick_hours,
    )
    updated_funding = pos.funding_collected + accrual

    # ---- Live cross-venue basis ----
    long_mark_raw = ctx.get_marks(pos.long_venue, pos.long_symbol)
    short_mark_raw = ctx.get_marks(pos.short_venue, pos.short_symbol)
    long_mark = _extract_mark(long_mark_raw)
    short_mark = _extract_mark(short_mark_raw)
    live_basis: float | None = None
    if long_mark is not None and short_mark is not None:
        live_basis = _cross_venue_basis(long_mark, short_mark)

    # ---- ATR-based SL/TP ----
    atr = ctx.get_atr_15m(pos.asset) or 0.0
    qty_float = float(pos.quantity)
    sl_threshold = -ctx.config.atr_sl_multiplier * atr * qty_float
    tp_threshold = ctx.config.atr_tp_multiplier * atr * qty_float

    # ---- Hold duration ----
    hold_hours = (now - pos.opened_at).total_seconds() / 3600.0

    # ---- Decision priority: STOP > TP > SPREAD > MAX_HOLD ----
    close_reason: CloseReason | None = None
    if atr > 0:
        if float(updated_funding) <= sl_threshold:
            close_reason = CloseReason.STOP_LOSS
        elif float(updated_funding) >= tp_threshold:
            close_reason = CloseReason.TAKE_PROFIT
    if close_reason is None and live_basis is not None:
        # Close if the live basis has shrunk to a fraction of the entry
        # spread (strict <, so equal-to-threshold still holds).
        normalised_threshold = (ctx.config.spread_normalised_ratio
                                * pos.entry_spread_pct / 100.0)
        if live_basis < normalised_threshold:
            close_reason = CloseReason.SPREAD_NORMALISED
    if close_reason is None and hold_hours > ctx.config.max_hold_hours:
        close_reason = CloseReason.MAX_HOLD

    return MonitorDecision(
        close=close_reason is not None,
        reason=close_reason,
        funding_collected_this_tick=accrual,
        hold_duration_hours=hold_hours,
        exit_spread_pct=(live_basis * 100.0) if live_basis is not None else None,
    )




async def _load_open_positions() -> list[tuple[PositionState, str, str]]:
    """Return ``(PositionState, long_symbol, short_symbol)`` for every OPEN position.

    ``long_symbol`` and ``short_symbol`` are pulled from the linked
    Opportunity so the monitor can pass them to the providers when
    fetching mark prices and funding rates.
    """
    from sqlalchemy import select as _select

    from app.models import Opportunity as _Opp
    from app.models import Position as _Position
    from app.models import PositionStatus as _PS
    async with db.session_factory() as session:
        rows = (await session.execute(
            _select(_Position).where(_Position.status == _PS.OPEN)
            .order_by(_Position.opened_at.asc())
        )).scalars().all()
        # Resolve long/short_symbol via a single bulk query.
        opp_ids = [r.opportunity_id for r in rows if r.opportunity_id]
        opps_by_id: dict[str, _Opp] = {}
        if opp_ids:
            opp_rows = (await session.execute(
                _select(_Opp).where(_Opp.id.in_(opp_ids))
            )).scalars().all()
            opps_by_id = {o.id: o for o in opp_rows}
        result = []
        for row in rows:
            opp = opps_by_id.get(row.opportunity_id) if row.opportunity_id else None
            long_symbol = (opp.long_symbol if opp else f"{row.long_venue}:USDT")
            short_symbol = (opp.short_symbol if opp else f"{row.short_venue}:USDT")
            entry_spread_pct = (
                float(opp.spread_pct) if opp and opp.spread_pct else 0.0
            )
            pos_state = PositionState(
                id=row.id,
                asset=row.asset,
                long_venue=row.long_venue,
                short_venue=row.short_venue,
                long_symbol=long_symbol,
                short_symbol=short_symbol,
                quantity=row.quantity,
                entry_price_long=row.entry_price_long,
                entry_price_short=row.entry_price_short,
                entry_spread_pct=entry_spread_pct,
                funding_collected=row.funding_collected,
                opened_at=row.opened_at,
            )
            result.append((pos_state, long_symbol, short_symbol))
        return result


__all__ = [
    "CloseReason",
    "MonitorConfig",
    "MonitorContext",
    "PositionState",
    "MonitorDecision",
    "evaluate_position",
    "_load_open_positions",
]
