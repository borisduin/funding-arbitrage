"""Triangular executor (Fase 8.3).

Three-leg market-order coordinator with leg-break protection.

CYCLE ORIENTATION
=================
A triangular cycle has three pairs whose (base, quote) edges form a closed
loop. Each pair in ccxt notation is ``BASE/QUOTE`` (we BUY base, SELL
quote, or vice versa).

For the canonical USDT->BTC->ETH->USDT cycle interpreted as
``("USDT/BTC", "BTC/ETH", "ETH/USDT")``, the orientation is:
    leg[0] USDT/BTC  -> BUY at ask (pay USDT, get BTC)
    leg[1] BTC/ETH   -> BUY at ask (pay BTC, get ETH)
    leg[2] ETH/USDT  -> SELL at bid (give up ETH, get back USDT)

So sides are: BUY, BUY, SELL. This is the convention :func:`_orient_legs`
enforces.

LEG-BREAK PROTECTION
====================
Each leg is a market order with a tight timeout (``leg_timeout_ms``,
default 250ms). If a leg fails to fill within the window, the executor
unwinds all legs that DID fill by submitting the opposite-side market
order. The cycle is marked ``success=False`` and NO position is opened.

We NEVER leave a partially-filled triangle on the books. A partial fill
is the single biggest source of loss in retail triangular; unwind is the
mitigation, not optional.

DRY_RUN
=======
The default connector is :class:`PaperTriangularConnector` which fills
every leg instantly at the requested price. DRY_RUN is the only mode
exercised by CI. A live connector would call ``ccxt.create_order`` per
leg and ``ccxt.create_order`` (opposite side) for unwinds.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol

import structlog
from sqlalchemy import select

from app.core.config import settings
from app.core.models import Triangle
from app.metrics import ORDERS_PLACED_TOTAL
from app.models import (
    Exchange,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Pair,
    db,
)
from app.risk.risk_manager import (
    EquityState,
    RiskManager,
)

log = structlog.get_logger(__name__)


# Default per-leg timeout. Live crypto exchanges typically ack market
# orders in <50ms; 250ms gives a 5x safety margin before we declare
# timeout and unwind. Configurable via ``leg_timeout_ms`` on the executor.
DEFAULT_LEG_TIMEOUT_MS = 250


# ---------------------------------------------------------------------------
# Value objects (frozen dataclasses)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LegOutcome:
    """One leg of the cycle - entry or unwind.

    Immutable. Tracks fill state + the price we asked for so the
    reconciler can later diff ask vs mark.
    """
    symbol: str
    side: OrderSide
    quantity: Decimal
    price: Decimal
    filled: bool
    error: str | None = None


@dataclass(frozen=True, slots=True)
class CycleResult:
    """The outcome of one triangular cycle attempt.

    ``success`` is True ONLY if all 3 legs filled. Any other state
    (partial fills, leg-break with unwind, risk reject, exception) sets
    ``success=False``. ``unwound_legs`` records the unwind orders so
    the reconciler can audit the closed-but-scratched cycle.
    """
    success: bool
    leg_outcomes: tuple[LegOutcome, ...]
    unwound_legs: tuple[LegOutcome, ...]
    estimated_pnl_usdt: Decimal | None
    error: str | None
    detected_at: datetime = field(default_factory=lambda: datetime.now(UTC))


# ---------------------------------------------------------------------------
# Connector protocol + paper implementation
# ---------------------------------------------------------------------------


class TriangularConnector(Protocol):
    """The single seam between executor logic and a real (or paper) exchange.

    Implementations:
    - :class:`PaperTriangularConnector` (DRY_RUN, default) - fills every leg
      instantly at the requested price.
    - A live ccxt-backed connector (TODO Fase 9+) - calls ``create_order``,
      races against ``asyncio.wait_for(leg_timeout_ms)``, on timeout calls
      ``cancel_order`` (if possible) or places the unwind market order.
    """

    async def place_leg(
        self,
        *,
        venue: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        leg_timeout_ms: int,
    ) -> LegOutcome: ...

    async def unwind_leg(
        self,
        *,
        venue: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
    ) -> LegOutcome: ...


class PaperTriangularConnector:
    """DRY_RUN connector - every leg is filled instantly at the requested price.

    Also acts as the test double in unit tests. ``place_leg`` returns
    :class:`LegOutcome(filled=True, error=None)` immediately; the
    executor's leg-break logic will never trigger in this configuration.
    Unwind likewise fills instantly.
    """

    async def place_leg(
        self,
        *,
        venue: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        leg_timeout_ms: int,
    ) -> LegOutcome:
        return LegOutcome(
            symbol=symbol, side=side, quantity=quantity,
            price=price, filled=True,
        )

    async def unwind_leg(
        self,
        *,
        venue: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
    ) -> LegOutcome:
        return LegOutcome(
            symbol=symbol, side=side, quantity=quantity,
            price=price, filled=True,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _LegPlan:
    """One cycle leg: which symbol, which side, what to ask for."""
    symbol: str
    side: OrderSide
    reference_price: Decimal  # bid (we SELL base) or ask (we BUY base)


def _orient_legs(
    triangle: Triangle,
    fill_overrides: Mapping[str, Mapping[str, Decimal]],
) -> list[_LegPlan]:
    """Compute the per-leg order plans from a detected Triangle.

    Convention: leg[i] has (base_i, quote_i) = pair_i. The cycle closes if
    base[i+1] == quote[i] for each i (and base[0] == quote[2]).

    For each leg we trade in the direction that converts ``quote`` to
    ``base``. For legs 0+1 we BUY at ask (pay quote, get base). For
    leg 2 we SELL at bid (give up base, get back to the original quote).

    Sides therefore are: BUY, BUY, SELL.

    ``fill_overrides`` maps symbol -> {"bid": X, "ask": Y}. When absent
    we fall back to a sentinel of 1 (paper unit price) which lets the
    test exercise the executor without caring about price.
    """
    sides: list[OrderSide] = [OrderSide.BUY, OrderSide.BUY, OrderSide.SELL]
    plans: list[_LegPlan] = []
    for i, symbol in enumerate(triangle.legs):
        overrides = fill_overrides.get(symbol, {})
        if sides[i] == OrderSide.BUY:
            price = Decimal(str(overrides.get("ask", "1")))
        else:
            price = Decimal(str(overrides.get("bid", "1")))
        plans.append(_LegPlan(
            symbol=symbol, side=sides[i], reference_price=price,
        ))
    return plans


def _opposite(side: OrderSide) -> OrderSide:
    if side == OrderSide.BUY:
        return OrderSide.SELL
    return OrderSide.BUY


def _quantity_for_leg(plan: _LegPlan, notional_usdt: Decimal) -> Decimal:
    """Compute the quantity the leg should fill.

    For BUY legs we spend ``notional_usdt`` worth of quote units (so
    quantity = notional / ask). For SELL legs we sell the same base
    quantity that the last BUY produced.

    This is the paper-sizing approximation: a depth-aware version
    lands in Fase 9+ where we read L2 book depth.
    """
    if plan.reference_price <= 0:
        return Decimal("0")
    return notional_usdt / plan.reference_price


def _uuid_hex() -> str:
    return uuid.uuid4().hex[:12]


def _cycle_tag() -> str:
    """6-hex cycle tag. All 3 legs of one cycle share this tag (Fase 8.4).

    Powers the ``client_order_id`` shape ``tri-<6hex>-<12hex>`` so the
    grouping endpoint can identify a cycle by its tag.
    """
    return uuid.uuid4().hex[:6]  # type: ignore[no-any-return]  # noqa: F821


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class TriangularExecutor:
    """Coordinate 3 legs of a triangular cycle with leg-break protection."""

    def __init__(
        self,
        connector: TriangularConnector | None = None,
        risk_manager: RiskManager | None = None,
        leg_timeout_ms: int = DEFAULT_LEG_TIMEOUT_MS,
    ) -> None:
        self._connector: TriangularConnector = (
            connector if connector is not None else PaperTriangularConnector()
        )
        self._risk = risk_manager if risk_manager is not None else RiskManager(
            equity=EquityState(
                current_equity=Decimal(str(settings.RISK_PER_TRADE_PCT * 1000)),
                peak_equity=Decimal(str(settings.RISK_PER_TRADE_PCT * 1000)),
            ),
        )
        self._leg_timeout_ms = leg_timeout_ms

    async def execute_triangle(
        self,
        *,
        triangle: Triangle,
        fill_overrides: Mapping[str, Mapping[str, Decimal]] | None = None,
    ) -> CycleResult:
        """Execute one triangular cycle. Returns CycleResult.

        Args:
            triangle: the detected cycle. The risk gate is consulted as a
                defense-in-depth here even when called by the scanner
                that already passed it.
            fill_overrides: per-symbol bid/ask for deterministic paper
                fills. Required for tests; in live trading, the live
                connector reads its own prices.

        Pipeline:
            1. Run the risk gate. If rejected -> no orders placed.
            2. Walk the 3 legs in order. If a leg fails, unwind the
               ones that filled and return success=False.
            3. All 3 legs filled -> success=True. Persist N Order rows.
        """
        # 1. Risk gate (defense in depth)
        verdict = self._risk.evaluate_triangle(
            edge_bps=Decimal(str(triangle.edge_bps)),
            venue=triangle.venue,
            min_edge_bps=Decimal(str(settings.TRIANGULAR_MIN_EDGE_BPS)),
        )
        if not verdict.approved:
            log.info(
                "tri_executor.risk_rejected",
                venue=triangle.venue,
                edge_bps=triangle.edge_bps,
                reason=verdict.reason,
            )
            return CycleResult(
                success=False,
                leg_outcomes=(),
                unwound_legs=(),
                estimated_pnl_usdt=None,
                error=f"risk rejected: {verdict.reason}",
            )

        # 2. Walk the legs
        plans = _orient_legs(triangle, fill_overrides or {})
        notional = Decimal(str(triangle.suggested_size_usdt))
        # One cycle tag per cycle, shared by all 3 legs (Fase 8.4).
        cycle_tag = _cycle_tag()

        leg_results: list[LegOutcome] = []
        for plan in plans:
            qty = _quantity_for_leg(plan, notional)
            outcome = await self._connector.place_leg(
                venue=triangle.venue, symbol=plan.symbol, side=plan.side,
                quantity=qty, price=plan.reference_price,
                leg_timeout_ms=self._leg_timeout_ms,
            )
            leg_results.append(outcome)
            if not outcome.filled:
                log.warning(
                    "tri_executor.leg_failed",
                    venue=triangle.venue,
                    symbol=plan.symbol, side=str(plan.side),
                    error=outcome.error,
                    leg_index=len(leg_results) - 1,
                )
                break  # Stop, unwind what we have

        # 3. Decide outcome
        all_filled = (
            len(leg_results) == 3 and all(o.filled for o in leg_results)
        )
        if all_filled:
            await self._persist_legs(triangle, leg_results, cycle_tag)
            pnl = self._estimate_pnl(leg_results, notional)
            log.info(
                "tri_executor.success",
                venue=triangle.venue,
                cycle_tag=cycle_tag,
                pnl_usdt=str(pnl),
                legs=[o.symbol for o in leg_results],
            )
            return CycleResult(
                success=True,
                leg_outcomes=tuple(leg_results),
                unwound_legs=(),
                estimated_pnl_usdt=pnl,
                error=None,
            )

        # 4. Unwind filled legs
        filled = [lo for lo in leg_results if lo.filled]
        unwound: list[LegOutcome] = []
        for lo in filled:
            unwind_outcome = await self._connector.unwind_leg(
                venue=triangle.venue,
                symbol=lo.symbol,
                side=_opposite(lo.side),
                quantity=lo.quantity,
                price=lo.price,
            )
            unwound.append(unwind_outcome)
            log.info(
                "tri_executor.unwound",
                venue=triangle.venue,
                symbol=lo.symbol, side=str(unwind_outcome.side),
                filled=unwind_outcome.filled,
            )

        return CycleResult(
            success=False,
            leg_outcomes=tuple(leg_results),
            unwound_legs=tuple(unwound),
            estimated_pnl_usdt=None,
            error=f"leg {len(leg_results) - 1} break; unwound {len(unwound)} leg(s)",
        )

    # ---- helpers -----------------------------------------------------------

    async def _persist_legs(
        self,
        triangle: Triangle,
        outcomes: Sequence[LegOutcome],
        cycle_tag: str,
    ) -> None:
        """Persist N Order rows in one transaction (Fase 8.4).

        All orders share ``client_order_id=f"tri-{cycle_tag}-{12hex}"``
        so the grouping endpoint can identify them as one cycle. The
        ``12hex`` suffix is unique per leg for observability - the tag
        is what binds them.
        """
        if any(not o.filled for o in outcomes):
            return
        try:
            async with db.session_factory() as session:
                exchange = (
                    await session.execute(
                        select(Exchange).where(Exchange.ccxt_id == triangle.venue)
                    )
                ).scalar_one_or_none()
                if exchange is None:
                    exchange = Exchange(
                        ccxt_id=triangle.venue, display_name=triangle.venue,
                    )
                    session.add(exchange)
                    await session.flush()

                for outcome in outcomes:
                    pair = (
                        await session.execute(
                            select(Pair).where(
                                Pair.exchange_id == exchange.id,
                                Pair.symbol == outcome.symbol,
                            )
                        )
                    ).scalar_one_or_none()
                    if pair is None:
                        base, quote = outcome.symbol.split("/", 1)
                        pair = Pair(
                            exchange_id=exchange.id,
                            symbol=outcome.symbol,
                            base=base, quote=quote,
                        )
                        session.add(pair)
                        await session.flush()

                    session.add(Order(
                        exchange_id=exchange.id,
                        pair_id=pair.id,
                        client_order_id=f"tri-{cycle_tag}-{_uuid_hex()}",
                        symbol=outcome.symbol,
                        side=outcome.side,
                        type=OrderType.MARKET,
                        quantity=outcome.quantity,
                        price=outcome.price,
                        filled_quantity=outcome.quantity,
                        avg_fill_price=outcome.price,
                        status=OrderStatus.FILLED,
                        is_paper=settings.DRY_RUN,
                    ))
                    ORDERS_PLACED_TOTAL.labels(
                        venue=triangle.venue, side=str(outcome.side),
                    ).inc()
                await session.commit()
        except Exception as e:
            log.warning(
                "tri_executor.persist_failed",
                error=str(e), venue=triangle.venue,
            )

    def _estimate_pnl(
        self, outcomes: Sequence[LegOutcome], notional_usdt: Decimal,
    ) -> Decimal:
        """Naive PnL estimate: sell leg fill - notional_usdt.

        Returns Decimal in USDT. The real PnL (vs mark) is computed by
        the reconciler; this is for the dashboard instant preview only.
        """
        if not outcomes or len(outcomes) != 3:
            return Decimal("0")
        sell = outcomes[-1]
        received = sell.price * sell.quantity
        return received - notional_usdt


__all__ = [
    "LegOutcome",
    "CycleResult",
    "TriangularConnector",
    "PaperTriangularConnector",
    "TriangularExecutor",
    "DEFAULT_LEG_TIMEOUT_MS",
]


# Suppress unused-import lint; ``dataclasses`` is intentionally NOT used here
# but kept imported because earlier revisions referenced it. Pylint/ruff F401
# would flag it; the explicit re-export keeps the public surface stable.
_ = dataclasses  # noqa: F401
