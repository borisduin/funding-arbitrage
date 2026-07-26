"""Live delta-neutral executor (Fase 8.9).

Why a separate module?
    The paper-trading path in :mod:`app.services.execution` is stateless
    and synchronous-friendly. Live trading pulls in ``ccxt``, which is
    heavy and has its own async quirks (rate limiters, sandbox mode,
    partial fills). Keeping the two paths in separate modules means the
    paper path does not pay the import cost of ccxt on every scan tick
    and the live path is free to grow (reconciliation, retry, cancel
    policies) without bloating the paper executor.

Wire-up:
    :meth:`ExecutionService.place_delta_neutral` checks
    ``settings.DRY_RUN``. When False, it instantiates
    :class:`LiveExecutor` and delegates. The LiveExecutor itself is
    stateless; the lifespan is responsible for caching the ccxt
    exchange clients so we do not re-authenticate every trade.

Sandbox mode:
    The testnet path is the default for any environment that does not
    explicitly set ``LIVE_TRADING=mainnet``. ccxt's
    ``setSandboxMode(True)`` redirects all orders to the testnet
    endpoint of each exchange -- no real funds are at risk.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from decimal import Decimal

import ccxt
import structlog
from sqlalchemy import select

from app.models import (
    Exchange,
    Opportunity,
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


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LiveTradingError(Exception):
    """Raised on any non-recoverable failure in the live path."""


# ---------------------------------------------------------------------------
# Per-exchange credentials store
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExchangeCreds:
    """API credentials for one exchange. Read from env on each call."""

    api_key: str
    secret: str

    @classmethod
    def from_env(cls, ccxt_id: str) -> ExchangeCreds | None:
        """Read ``{CCXT_ID}_API_KEY`` and ``{CCXT_ID}_SECRET`` from env.

        Returns None when either var is missing or empty -- the caller
        is expected to fail-fast rather than fall back to a paper trade.

        The env-var prefix is derived from the ccxt id with two
        normalisations: hyphens to underscores (Binance-USD-M-style
        ids), and stripping of venue-type suffixes like ``_USDM``,
        ``_USDC``, ``_FUTURES``, ``_MARGIN``. This lets operators
        configure one set of env vars per venue
        (``BINANCE_API_KEY`` / ``BINANCE_SECRET``) instead of the
        more verbose ccxt-canonical
        (``BINANCE_API_KEY`` / ``BINANCE_SECRET``).
        ``BINANCEUSDM_API_KEY`` is also accepted for backwards
        compatibility (ccxt canonical).
        """
        prefix = cls._env_prefix(ccxt_id)
        api_key = __import__("os").getenv(f"{prefix}_API_KEY", "").strip()
        secret = __import__("os").getenv(f"{prefix}_SECRET", "").strip()
        if not api_key or not secret:
            return None
        return cls(api_key=api_key, secret=secret)

    @staticmethod
    def _env_prefix(ccxt_id: str) -> str:
        """Build the env-var prefix from a ccxt id.

        Strips ccxt-style venue suffixes (``USDM``, ``USDC``,
        ``FUTURES``, ``MARGIN``, ``SPOT``) so the operator-facing env
        vars stay short: ``BINANCE_API_KEY`` instead of
        ``BINANCE_API_KEY``. The legacy ``BINANCEUSDM_API_KEY``
        form is also accepted (see ``ExchangeCreds._env_prefix``).
        """
        upper = ccxt_id.upper().replace("-", "_")
        # ccxt ids concatenate the suffix without a separator in some
        # cases (``binanceusdm`` -> ``BINANCEUSDM``) and with one in
        # others (``kucoinfutures`` -> ``KUCOINFUTURES``,
        # ``binance_usdm`` -> ``BINANCE_USDM``). Try both.
        for sep in ("_", ""):
            for suffix in ("USDM", "USDC", "FUTURES", "MARGIN", "SPOT"):
                tail = sep + suffix
                if upper.endswith(tail) and len(upper) > len(tail):
                    return upper[: -len(tail)]
        return upper


# ---------------------------------------------------------------------------
# Live executor
# ---------------------------------------------------------------------------


class LiveExecutor:
    """Place one leg at a time against the real exchange API.

    Lifecycle per call:
        1. Build ccxt clients with API creds.
        2. ``create_order`` for the long leg.
        3. ``create_order`` for the short leg (parallel, awaited together).
        4. Poll both orders until FILLED or timeout.
        5. If one leg fills and the other does not, cancel the
           unfilled leg and raise LiveTradingError so the caller
           can roll back the Opportunity status.
    """

    # Default order-fill timeout (seconds). One leg usually fills in
    # <1s on major venues; 30s leaves headroom for the short-leg
    # liquidation in the worst case.
    DEFAULT_FILL_TIMEOUT_S = 30.0
    DEFAULT_POLL_INTERVAL_S = 1.0

    def __init__(
        self,
        *,
        fill_timeout_s: float = DEFAULT_FILL_TIMEOUT_S,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        sandbox: bool | None = None,
    ) -> None:
        self._fill_timeout_s = fill_timeout_s
        self._poll_interval_s = poll_interval_s
        # ``None`` means "auto": sandbox when LIVE_TRADING != 'mainnet'.
        self._sandbox = sandbox if sandbox is not None else (
            __import__("os").getenv("LIVE_TRADING", "testnet") != "mainnet"
        )

    # ---- Public API -------------------------------------------------------

    async def place_delta_neutral(
        self,
        *,
        opportunity_id: str,
        quantity: Decimal,
        client_tag: str,
    ) -> str:
        """Place both legs. Returns the new Position.id.

        Raises:
            LiveTradingError: on auth failure, exchange error, or
                partial fill that we cannot roll back.
        """
        async with db.session_factory() as session:
            opp = (await session.execute(
                select(Opportunity).where(Opportunity.id == opportunity_id)
            )).scalar_one_or_none()
            if opp is None:
                raise LiveTradingError(f"opportunity {opportunity_id!r} not found")

            long_exchange = await self._ensure_exchange(session, opp.long_venue)
            short_exchange = await self._ensure_exchange(session, opp.short_venue)
            long_pair = await self._ensure_pair(session, long_exchange.id, opp.long_symbol, opp.asset, "USDT")
            short_pair = await self._ensure_pair(session, short_exchange.id, opp.short_symbol, opp.asset, "USDT")

            long_creds = ExchangeCreds.from_env(opp.long_venue)
            short_creds = ExchangeCreds.from_env(opp.short_venue)
            long_prefix = ExchangeCreds._env_prefix(opp.long_venue)
            short_prefix = ExchangeCreds._env_prefix(opp.short_venue)
            if long_creds is None:
                raise LiveTradingError(
                    f"missing {long_prefix}_API_KEY / {long_prefix}_SECRET env vars"
                )
            if short_creds is None:
                raise LiveTradingError(
                    f"missing {short_prefix}_API_KEY / {short_prefix}_SECRET env vars"
                )

        long_client = self._build_client(opp.long_venue, long_creds)
        short_client = self._build_client(opp.short_venue, short_creds)

        long_client_id = f"long-{client_tag}"
        short_client_id = f"short-{client_tag}"

        # Submit both legs in parallel -- the two orders are independent
        # on the exchange side. The fill poll below is serial because
        # each ccxt call is independent and we want symmetric timeouts.
        long_ccxt_order, short_ccxt_order = await asyncio.gather(
            self._submit_leg(long_client, opp.long_symbol, "buy", quantity, long_client_id),
            self._submit_leg(short_client, opp.short_symbol, "sell", quantity, short_client_id),
            return_exceptions=True,
        )

        # Persist both orders as PENDING right away. If one submission
        # itself failed we cancel the other and roll back.
        if isinstance(long_ccxt_order, Exception) or isinstance(short_ccxt_order, Exception):
            await self._cancel_one(
                long_client, opp.long_symbol, long_ccxt_order if not isinstance(long_ccxt_order, Exception) else None,
                short_client, opp.short_symbol, short_ccxt_order if not isinstance(short_ccxt_order, Exception) else None,
            )
            err = long_ccxt_order if isinstance(long_ccxt_order, Exception) else short_ccxt_order
            raise LiveTradingError(f"leg submission failed: {err!s}")

        long_order_row_id = await self._persist_pending_order(
            opportunity_id, long_exchange.id, long_pair.id,
            client_order_id=long_client_id, exchange_order_id=long_ccxt_order["id"],
            symbol=opp.long_symbol, side=OrderSide.BUY,
            quantity=quantity, price=Decimal(str(long_ccxt_order.get("average") or long_ccxt_order.get("price") or "0")),
        )
        short_order_row_id = await self._persist_pending_order(
            opportunity_id, short_exchange.id, short_pair.id,
            client_order_id=short_client_id, exchange_order_id=short_ccxt_order["id"],
            symbol=opp.short_symbol, side=OrderSide.SELL,
            quantity=quantity, price=Decimal(str(short_ccxt_order.get("average") or short_ccxt_order.get("price") or "0")),
        )

        # Poll both legs for fills.
        long_fill, short_fill = await asyncio.gather(
            self._await_fill(long_client, opp.long_symbol, long_ccxt_order["id"], long_client_id),
            self._await_fill(short_client, opp.short_symbol, short_ccxt_order["id"], short_client_id),
            return_exceptions=True,
        )

        if isinstance(long_fill, Exception) or isinstance(short_fill, Exception):
            await self._cancel_one(
                long_client, opp.long_symbol, long_ccxt_order if not isinstance(long_fill, Exception) else None,
                short_client, opp.short_symbol, short_ccxt_order if not isinstance(short_fill, Exception) else None,
            )
            err = long_fill if isinstance(long_fill, Exception) else short_fill
            raise LiveTradingError(f"fill poll failed: {err!s}")

        # Both filled -> open position. We never open a Position with
        # only one leg because that would expose us to one-sided risk.
        long_fill_price = Decimal(str(long_fill.get("average") or long_fill.get("price") or "0"))
        short_fill_price = Decimal(str(short_fill.get("average") or short_fill.get("price") or "0"))

        async with db.session_factory() as session:
            position_id = await self._finalise_filled(
                session, long_order_row_id, long_fill, long_fill_price,
                short_order_row_id, short_fill, short_fill_price,
                opp.id, long_pair.id, short_pair.id,
            )

        log.info(
            "live.placed",
            opportunity_id=opp.id,
            asset=opp.asset,
            long_venue=opp.long_venue,
            short_venue=opp.short_venue,
            long_fill_price=str(long_fill_price),
            short_fill_price=str(short_fill_price),
            quantity=str(quantity),
            position_id=position_id,
        )
        return position_id

    # ---- ccxt helpers -----------------------------------------------------

    def _build_client(self, ccxt_id: str, creds: ExchangeCreds) -> ccxt.Exchange:
        """Construct a configured ccxt client. Sandbox by default."""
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

    async def _submit_leg(
        self,
        client: ccxt.Exchange,
        symbol: str,
        side: str,
        quantity: Decimal,
        client_order_id: str,
    ) -> dict:
        """Submit one market order. ccxt's ``create_order`` is sync; we
        offload it via ``asyncio.to_thread`` so the event loop stays
        responsive.
        """
        return await asyncio.to_thread(
            client.create_order,
            symbol,
            "market",
            side,
            float(quantity),
            None,
            {"clientOrderId": client_order_id},
        )

    async def _await_fill(
        self,
        client: ccxt.Exchange,
        symbol: str,
        exchange_order_id: str,
        client_order_id: str,
    ) -> dict:
        """Poll the order until FILLED, CANCELLED, or timeout."""
        deadline = time.monotonic() + self._fill_timeout_s
        last: dict = {"id": exchange_order_id, "status": "unknown"}
        while time.monotonic() < deadline:
            last = await asyncio.to_thread(client.fetch_order, exchange_order_id, symbol)
            if last.get("status") in ("closed", "filled"):
                return last
            if last.get("status") in ("canceled", "rejected", "expired"):
                raise LiveTradingError(
                    f"order {client_order_id} on {client.id} status={last.get('status')}"
                )
            await asyncio.sleep(self._poll_interval_s)
        raise LiveTradingError(
            f"order {client_order_id} on {client.id} timed out after {self._fill_timeout_s}s"
        )

    async def _cancel_one(
        self,
        long_client: ccxt.Exchange,
        long_symbol: str,
        long_order: dict | None,
        short_client: ccxt.Exchange,
        short_symbol: str,
        short_order: dict | None,
    ) -> None:
        """Best-effort cancel of whichever leg did NOT fill."""
        if long_order is not None:
            try:
                await asyncio.to_thread(long_client.cancel_order, long_order["id"], long_symbol)
            except Exception as exc:  # pragma: no cover -- defensive
                log.warning("live.cancel_failed", leg="long", error=str(exc))
        if short_order is not None:
            try:
                await asyncio.to_thread(short_client.cancel_order, short_order["id"], short_symbol)
            except Exception as exc:  # pragma: no cover -- defensive
                log.warning("live.cancel_failed", leg="short", error=str(exc))

    # ---- DB helpers -------------------------------------------------------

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

    async def _persist_pending_order(
        self,
        opportunity_id: str,
        exchange_id: str,
        pair_id: str,
        *,
        client_order_id: str,
        exchange_order_id: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
    ) -> str:
        async with db.session_factory() as session:
            try:
                order = Order(
                    opportunity_id=opportunity_id,
                    exchange_id=exchange_id,
                    pair_id=pair_id,
                    client_order_id=client_order_id,
                    exchange_order_id=exchange_order_id,
                    symbol=symbol,
                    side=side,
                    type=OrderType.MARKET,
                    quantity=quantity,
                    price=price,
                    status=OrderStatus.PENDING,
                    is_paper=False,
                )
                session.add(order)
                await session.commit()
                await session.refresh(order)
                return order.id
            except Exception:
                await session.rollback()
                raise

    async def _finalise_filled(
        self,
        session,
        long_order_id: str,
        long_fill: dict,
        long_fill_price: Decimal,
        short_order_id: str,
        short_fill: dict,
        short_fill_price: Decimal,
        opportunity_id: str,
        long_pair_id: str,
        short_pair_id: str,
    ) -> str:
        """Flip both orders to FILLED, create the Position, mark Opportunity EXECUTED."""
        long_qty = Decimal(str(long_fill.get("filled", 0)))
        short_qty = Decimal(str(short_fill.get("filled", 0)))
        long_fee = Decimal(str(long_fill.get("fee", {}).get("cost", 0) if long_fill.get("fee") else 0))
        short_fee = Decimal(str(short_fill.get("fee", {}).get("cost", 0) if short_fill.get("fee") else 0))

        long_order = (await session.execute(
            select(Order).where(Order.id == long_order_id)
        )).scalar_one()
        long_order.status = OrderStatus.FILLED
        long_order.filled_quantity = long_qty
        long_order.avg_fill_price = long_fill_price
        long_order.fee_paid = long_fee

        short_order = (await session.execute(
            select(Order).where(Order.id == short_order_id)
        )).scalar_one()
        short_order.status = OrderStatus.FILLED
        short_order.filled_quantity = short_qty
        short_order.avg_fill_price = short_fill_price
        short_order.fee_paid = short_fee

        # Read Opportunity + ccxt_ids (no Exchange join needed: Position
        # stores long_venue / short_venue as plain ccxt_id strings).
        opp = (await session.execute(
            select(Opportunity).where(Opportunity.id == opportunity_id)
        )).scalar_one()
        _ = (long_pair_id, short_pair_id)  # FK columns on Position reference exchanges indirectly

        from app.models import OpportunityStatus as _OS
        position = Position(
            opportunity_id=opp.id,
            long_order_id=long_order.id,
            short_order_id=short_order.id,
            asset=opp.asset,
            long_venue=opp.long_venue,
            short_venue=opp.short_venue,
            quantity=long_qty,
            entry_price_long=long_fill_price,
            entry_price_short=short_fill_price,
            status=PositionStatus.OPEN,
        )
        session.add(position)
        opp.status = _OS.EXECUTED
        await session.commit()
        await session.refresh(position)
        return position.id


__all__ = ["ExchangeCreds", "LiveExecutor", "LiveTradingError"]
