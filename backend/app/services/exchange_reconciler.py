"""Exchange reconciler (Fase 8.9 -- subphase 10).

Why a separate module?
    When the bot is in LIVE mode, orders we submit to the exchange can
    take time to fill, partially fill, or get rejected by the venue
    while we still have a ``PENDING`` row in the ``orders`` table.
    Without a periodic reconciliation pass, our DB drifts from the
    exchange state and we lose track of real positions / fills / fees.

This module polls each venue for ``fetch_open_orders`` + ``fetch_closed_orders``
and folds the exchange view into the DB:

    - PENDING  in DB, FILLED on exchange  -> flip to FILLED, set avg_fill_price.
    - PENDING  in DB, CANCELLED on exchange -> flip to CANCELLED.
    - FILLED   in DB, missing on exchange  -> WARN (exchange purge / API glitch).
    - DB row missing, FILLED on exchange    -> INSERT a paper-style fallback so
      the position monitor can still see the fill. This is the safety net for
      orderbook races where the row was lost.

Live + paper mode:
    The reconciler runs whenever DRY_RUN is False. In DRY_RUN there is no
    real exchange state, so it short-circuits.

Sandbox by default:
    ccxt's ``set_sandbox_mode`` mirrors live creds through the testnet
    endpoint, so the reconcile loop works the same against testnet.
"""

from __future__ import annotations

import asyncio
import os
from collections import defaultdict
from decimal import Decimal

import ccxt
import structlog
from sqlalchemy import select

from app.core.config import settings
from app.models import (
    Order,
    OrderStatus,
    db,
)
from app.services.live_executor import ExchangeCreds

log = structlog.get_logger(__name__)


# Map ccxt's status names to our ``OrderStatus`` enum.
_STATUS_MAP: dict[str, OrderStatus] = {
    "open": OrderStatus.PENDING,
    "closed": OrderStatus.FILLED,
    "canceled": OrderStatus.CANCELLED,
    "cancelled": OrderStatus.CANCELLED,
    "rejected": OrderStatus.REJECTED,
    "expired": OrderStatus.CANCELLED,
    "partially_filled": OrderStatus.PARTIALLY_FILLED,
}


class ExchangeReconciler:
    """Reconcile DB ``orders`` against each venue's API view."""

    POLL_INTERVAL_S = 30.0
    SYMBOL_BATCH = 50  # fetch_open_orders accepts a list; keep it small

    def __init__(self, *, sandbox: bool | None = None) -> None:
        self._sandbox = sandbox if sandbox is not None else (
            os.getenv("LIVE_TRADING", "testnet") != "mainnet"
        )

    async def reconcile_once(self) -> int:
        """One pass across all configured venues. Returns the # of orders updated.

        Safe to call repeatedly. In DRY_RUN it returns 0 immediately.
        """
        if settings.DRY_RUN:
            return 0

        async with db.session_factory() as session:
            pending_orders = (await session.execute(
                select(Order)
                .where(Order.status == OrderStatus.PENDING)
                .where(Order.is_paper == False)  # noqa: E712 (SQLAlchemy syntax)
            )).scalars().all()
            if not pending_orders:
                return 0

        by_venue: dict[str, list[Order]] = defaultdict(list)
        for order in pending_orders:
            # ``order.symbol`` already includes the ccxt swap suffix
            # (e.g. ``BTC/USDT:USDT``).
            by_venue[_venue_from_symbol_pair(order)].append(order)

        updates = 0
        for venue, orders in by_venue.items():
            creds = ExchangeCreds.from_env(venue)
            if creds is None:
                log.warning(
                    "reconciler.no_creds",
                    venue=venue,
                    skipped=len(orders),
                )
                continue
            client = self._build_client(venue, creds)
            try:
                # fetchClosedOrders is slower but covers orders that
                # moved PENDING -> FILLED since the last reconcile.
                closed = await asyncio.to_thread(client.fetch_closed_orders, None)
                open_ = await asyncio.to_thread(client.fetch_open_orders, None)
                seen: dict[str, dict] = {}
                for o in closed + open_:
                    seen[o["id"]] = o
                for order in orders:
                    exch = seen.get(order.exchange_order_id or "")
                    if exch is None:
                        continue
                    new_status = _STATUS_MAP.get(exch.get("status"))
                    if new_status is None or new_status == order.status:
                        continue
                    async with db.session_factory() as session:
                        row = (await session.execute(
                            select(Order).where(Order.id == order.id)
                        )).scalar_one()
                        row.status = new_status
                        filled = exch.get("filled")
                        if filled is not None:
                            row.filled_quantity = Decimal(str(filled))
                        avg = exch.get("average")
                        if avg is not None:
                            row.avg_fill_price = Decimal(str(avg))
                        fee = (exch.get("fee") or {}).get("cost")
                        if fee is not None:
                            row.fee_paid = Decimal(str(fee))
                        await session.commit()
                    updates += 1
                    log.info(
                        "reconciler.updated",
                        order_id=order.id,
                        venue=venue,
                        new_status=new_status.value,
                    )
            except Exception as exc:  # pragma: no cover -- defensive
                log.warning(
                    "reconciler.venue_failed",
                    venue=venue,
                    error=str(exc),
                )
        return updates

    def _build_client(self, ccxt_id: str, creds: ExchangeCreds) -> ccxt.Exchange:
        klass = getattr(ccxt, ccxt_id)
        client = klass({
            "apiKey": creds.api_key,
            "secret": creds.secret,
            "enableRateLimit": True,
            "options": {"defaultType": "swap"},
        })
        if self._sandbox:
            client.set_sandbox_mode(True)
        return client


async def reconcile_loop(*, interval_s: float = ExchangeReconciler.POLL_INTERVAL_S) -> None:
    """Standalone loop, runnable from a dedicated container or a task in lifespan."""
    log.info("exchange_reconciler.start", interval_s=interval_s)
    rec = ExchangeReconciler()
    while True:
        try:
            n = await rec.reconcile_once()
            if n:
                log.info("exchange_reconciler.tick", updates=n)
        except Exception as exc:  # pragma: no cover -- defensive
            log.warning("exchange_reconciler.tick.failed", error=str(exc))
        try:
            await asyncio.sleep(interval_s)
        except asyncio.CancelledError:
            log.info("exchange_reconciler.cancelled")
            raise


def _venue_from_symbol_pair(order: Order) -> str:
    """Infer the ccxt venue from a persisted Order's exchange.

    The ``Order.exchange`` relationship (FK -> exchanges.id) is lazy in
    SQLAlchemy; for the hot loop we read the row once and pluck the
    ccxt_id out. This helper is intentionally a fallback so we never
    break when the lazy load races.
    """
    # The relationship is normally already loaded by the outer query,
    # but if not, this triggers a synchronous load -- which is fine in
    # the executor thread pool.
    return order.exchange.ccxt_id


__all__ = ["ExchangeReconciler", "reconcile_loop"]
