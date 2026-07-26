"""Live Binance connector for triangular cycles (Fase 9.2).

Implements the :class:`TriangularConnector` protocol from
``app.services.tri_executor`` against Binance USD-M futures
(``binanceusdm`` via ccxt).

Why a dedicated class (and not just calling ccxt from the executor):
- Centralizes the venue whitelist (defense in depth: a wrong venue
  string in the scanner cannot place a real order).
- Owns the timeout/cancel/unwind policy per leg (the executor only
  walks legs and reacts to ``LegOutcome``).
- Owns the ``clientOrderId`` format so retries are idempotent at the
  exchange level — Binance rejects duplicate ``clientOrderId``
  within a 24h window which we exploit to dedupe on the wire.

SAFETY
------
This connector only fires when ``settings.DRY_RUN=False`` AND
``settings.TRIANGULAR_AUTO_EXECUTE=True`` (Fase 9.4 gate). The
protocol does NOT enforce the gate — the daemon does, in
:mod:`app.scripts.run_tri_scanner`. The connector itself refuses
non-Binance venues regardless of the gate.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import structlog

from app.models import OrderSide
from app.services.tri_executor import LegOutcome

log = structlog.get_logger(__name__)


# Whitelist of venues this connector is wired against. Refuse anything
# else so a misconfigured venue string in the scanner cannot place a
# live order on a venue that has no auth wired up here.
SUPPORTED_VENUES: frozenset[str] = frozenset({"binanceusdm"})


class BinanceTriangularConnector:
    """Binance USD-M live connector.

    Args:
        exchange: a ccxt ``binanceusdm`` exchange instance (sync or
            async). Tests pass a ``MagicMock`` with ``create_order``
            / ``cancel_order`` set to ``AsyncMock``. Production code
            passes the live ccxt instance from
            ``app.services.exchanges``.
    """

    def __init__(self, exchange: Any) -> None:
        self._exchange = exchange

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
        if venue not in SUPPORTED_VENUES:
            return LegOutcome(
                symbol=symbol, side=side, quantity=quantity,
                price=price, filled=False,
                error=f"venue {venue!r} not supported by BinanceTriangularConnector",
            )
        try:
            ack = await asyncio.wait_for(
                self._exchange.create_order(
                    symbol=symbol,
                    type="market",
                    side=str(side),
                    amount=float(quantity),
                    params={"clientOrderId": f"tri-live-{venue}-{symbol.replace('/', '')}-{int(price)}"},
                ),
                timeout=leg_timeout_ms / 1000.0,
            )
            if not self._is_filled(ack):
                return LegOutcome(
                    symbol=symbol, side=side, quantity=quantity,
                    price=price, filled=False,
                    error=f"exchange ack not filled: status={ack.get('status')!r}",
                )
            return LegOutcome(
                symbol=symbol, side=side, quantity=quantity,
                price=price, filled=True,
            )
        except TimeoutError:
            log.warning("tri_live.leg_timeout", venue=venue, symbol=symbol, side=str(side))
            return LegOutcome(
                symbol=symbol, side=side, quantity=quantity,
                price=price, filled=False, error="leg ack timeout",
            )
        except Exception as exc:
            log.warning(
                "tri_live.leg_failed", venue=venue, symbol=symbol,
                side=str(side), error=str(exc),
            )
            return LegOutcome(
                symbol=symbol, side=side, quantity=quantity,
                price=price, filled=False, error=str(exc),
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
        if venue not in SUPPORTED_VENUES:
            return LegOutcome(
                symbol=symbol, side=side, quantity=quantity,
                price=price, filled=False,
                error=f"venue {venue!r} not supported by BinanceTriangularConnector",
            )
        opposite = _opposite_side(side)
        try:
            ack = await asyncio.wait_for(
                self._exchange.create_order(
                    symbol=symbol,
                    type="market",
                    side=str(opposite),
                    amount=float(quantity),
                    params={"clientOrderId": f"tri-unwind-{venue}-{symbol.replace('/', '')}-{int(price)}"},
                ),
                timeout=2.0,  # unwinds get a generous 2s; leg_timeout_ms is for entries
            )
            if not self._is_filled(ack):
                return LegOutcome(
                    symbol=symbol, side=opposite, quantity=quantity,
                    price=price, filled=False,
                    error=f"unwind ack not filled: status={ack.get('status')!r}",
                )
            return LegOutcome(
                symbol=symbol, side=opposite, quantity=quantity,
                price=price, filled=True,
            )
        except Exception as exc:
            log.error(
                "tri_live.unwind_failed", venue=venue, symbol=symbol,
                side=str(opposite), error=str(exc),
            )
            return LegOutcome(
                symbol=symbol, side=opposite, quantity=quantity,
                price=price, filled=False, error=str(exc),
            )

    @staticmethod
    def _is_filled(ack: dict[str, Any]) -> bool:
        """Binance may return ``closed`` (fully filled) or ``filled``.

        ``status`` is the canonical ccxt field; ``filled`` is the qty.
        We accept either signal of completion."""
        status = ack.get("status")
        if status in ("closed", "filled"):
            return True
        # ccxt unified: ``status="canceled"`` with partial fill means we
        # got SOME base; treat as unfilled to trigger unwind instead of
        # leaving a partial leg live.
        return False


def _opposite_side(side: OrderSide) -> OrderSide:
    return OrderSide.SELL if side == OrderSide.BUY else OrderSide.BUY


__all__ = ["BinanceTriangularConnector", "SUPPORTED_VENUES"]
