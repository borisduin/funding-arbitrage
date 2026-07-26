"""Execution service (paper-trade path).

``ExecutionService.place_delta_neutral`` consumes a previously-detected
opportunity and builds the two legs of a delta-neutral position: a BUY on
the long venue and a SELL on the short venue. In DRY_RUN both orders are
marked FILLED immediately at the requested entry prices so downstream
``Position`` accounting can exercise the full flow without touching a real
exchange. Live trading would extend this class with a real connector call
(``ccxt.create_order`` per leg) and would leave the orders in PENDING until
the exchange ack arrived.

Foreign keys to ``Exchange`` and ``Pair`` are resolved (or seeded on the
fly) per venue. That keeps the executor self-contained for tests and for
the first end-to-end run before the pairs loader is wired up.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

import structlog
from sqlalchemy import select

from app.core.config import settings
from app.metrics import ORDERS_PLACED_TOTAL
from app.models import (
    Exchange,
    Opportunity,
    OpportunityStatus,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Pair,
    Position,
    PositionStatus,
    db,
)

log = structlog.get_logger(__name__)

@dataclass(frozen=True)
class ExecutionResult:
    """Outcome of an attempted delta-neutral entry."""

    success: bool
    position_id: str | None = None
    long_order_id: str | None = None
    short_order_id: str | None = None
    error: str | None = None


class ExecutionService:
    """Builds paper positions and orders. Stateless."""

    async def place_delta_neutral(
        self,
        *,
        opportunity_id: str,
        quantity: Decimal,
        entry_price_long: Decimal,
        entry_price_short: Decimal,
        client_tag: str | None = None,
    ) -> ExecutionResult:
        # Dispatch to the live executor when DRY_RUN is explicitly
        # off. The default (settings.DRY_RUN=true) keeps the original
        # paper path so no real money moves by accident.
        if not settings.DRY_RUN:
            return await self._place_delta_neutral_live(
                opportunity_id=opportunity_id,
                quantity=quantity,
                client_tag=client_tag or uuid.uuid4().hex[:12],
            )
        async with db.session_factory() as session:
            try:
                opp = (await session.execute(
                    select(Opportunity).where(Opportunity.id == opportunity_id)
                )).scalar_one_or_none()
                if opp is None:
                    return ExecutionResult(success=False, error=f"opportunity {opportunity_id!r} not found")

                long_exchange = await self._ensure_exchange(session, opp.long_venue)
                short_exchange = await self._ensure_exchange(session, opp.short_venue)
                long_pair = await self._ensure_pair(session, long_exchange.id, opp.long_symbol, opp.asset, "USDT")
                short_pair = await self._ensure_pair(session, short_exchange.id, opp.short_symbol, opp.asset, "USDT")

                tag = client_tag or uuid.uuid4().hex[:12]
                long_order = Order(
                    opportunity_id=opp.id,
                    exchange_id=long_exchange.id,
                    pair_id=long_pair.id,
                    client_order_id=f"long-{tag}",
                    symbol=opp.long_symbol,
                    side=OrderSide.BUY,
                    type=OrderType.MARKET,
                    quantity=quantity,
                    price=entry_price_long,
                    filled_quantity=quantity,
                    avg_fill_price=entry_price_long,
                    status=OrderStatus.FILLED,
                    is_paper=True,
                )
                short_order = Order(
                    opportunity_id=opp.id,
                    exchange_id=short_exchange.id,
                    pair_id=short_pair.id,
                    client_order_id=f"short-{tag}",
                    symbol=opp.short_symbol,
                    side=OrderSide.SELL,
                    type=OrderType.MARKET,
                    quantity=quantity,
                    price=entry_price_short,
                    filled_quantity=quantity,
                    avg_fill_price=entry_price_short,
                    status=OrderStatus.FILLED,
                    is_paper=True,
                )
                session.add(long_order)
                session.add(short_order)
                await session.flush()

                position = Position(
                    opportunity_id=opp.id,
                    long_order_id=long_order.id,
                    short_order_id=short_order.id,
                    asset=opp.asset,
                    long_venue=opp.long_venue,
                    short_venue=opp.short_venue,
                    quantity=quantity,
                    entry_price_long=entry_price_long,
                    entry_price_short=entry_price_short,
                    status=PositionStatus.OPEN,
                )
                session.add(position)

                opp.status = OpportunityStatus.EXECUTED
                await session.commit()
                await session.refresh(position)
            except Exception as exc:
                await session.rollback()
                log.warning("execution.place_failed", error=str(exc), opportunity_id=opportunity_id)
                return ExecutionResult(success=False, error=str(exc))

        log.info(
            "execution.placed",
            position_id=position.id,
            asset=opp.asset,
            quantity=str(quantity),
        )
        # Prometheus counter (Fase 6.2): two orders per delta-neutral
        # position (long + short). Real or paper does not matter here;
        # the counter exposes order volume regardless of dry-run state.
        # Future Fase (live trading): also count rejected/failed orders
        # via a separate counter.
        ORDERS_PLACED_TOTAL.labels(venue=opp.long_venue, side="buy").inc()
        ORDERS_PLACED_TOTAL.labels(venue=opp.short_venue, side="sell").inc()
        return ExecutionResult(
            success=True,
            position_id=position.id,
            long_order_id=long_order.id,
            short_order_id=short_order.id,
        )

    async def _place_delta_neutral_live(
        self,
        *,
        opportunity_id: str,
        quantity: Decimal,
        client_tag: str,
    ) -> ExecutionResult:
        """Delegate to :class:`LiveExecutor` and reshape its outcome.

        Errors are caught and returned as ``ExecutionResult(success=False, ...)``
        so the caller (orchestrator, /orders/execute) does not have to
        handle live-trading-specific exceptions.
        """
        from app.services.live_executor import LiveExecutor, LiveTradingError

        try:
            live = LiveExecutor()
            position_id = await live.place_delta_neutral(
                opportunity_id=opportunity_id,
                quantity=quantity,
                client_tag=client_tag,
            )
        except LiveTradingError as exc:
            log.warning(
                "live.placement_failed",
                opportunity_id=opportunity_id,
                error=str(exc),
            )
            return ExecutionResult(success=False, error=str(exc))
        return ExecutionResult(
            success=True,
            position_id=position_id,
        )

    # ---- helpers -----------------------------------------------------------

    async def _ensure_exchange(self, session, ccxt_id: str) -> Exchange:
        existing = (await session.execute(
            select(Exchange).where(Exchange.ccxt_id == ccxt_id)
        )).scalar_one_or_none()
        if existing is not None:
            return existing
        exchange = Exchange(ccxt_id=ccxt_id, display_name=ccxt_id)
        session.add(exchange)
        await session.flush()
        return exchange

    async def _ensure_pair(
        self,
        session,
        exchange_id: str,
        symbol: str,
        base: str,
        quote: str,
    ) -> Pair:
        existing = (await session.execute(
            select(Pair).where(Pair.exchange_id == exchange_id, Pair.symbol == symbol)
        )).scalar_one_or_none()
        if existing is not None:
            return existing
        pair = Pair(exchange_id=exchange_id, symbol=symbol, base=base, quote=quote)
        session.add(pair)
        await session.flush()
        return pair


__all__ = ["ExecutionService", "ExecutionResult"]
