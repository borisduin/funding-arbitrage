"""Live orderbook stream bridge (Fase 8.1).

Connects one or more ccxt exchanges' `watch_order_book` WebSocket into
our in-process state. The triangular detector (app.core.triangular)
reads this state via ``OrderbookStream.snapshot()`` -> list[TopOfBook].

DESIGN
------
- One OrderbookStream per process. Configure which venues and which
  symbol universe to subscribe to (avoid the ccxt default which is
  "all symbols", which would flood memory and WS frames).
- Updates flow: ccxt WS frame -> _extract_bid_ask -> apply_update -> in-memory dict.
- Reading the snapshot is concurrent-safe (RLock-guarded).
- Reconnect: when watch_order_book raises (transient WS disconnect),
  the run() loop catches, sleeps reconnect_sec, and retries indefinitely.
  We deliberately do NOT abort the process - we are a scanner that
  runs for hours or days; transient errors are expected.

CALL SITES
----------
    stream = OrderbookStream(
        venues=["binance", "okx", "bybit"],
        symbols_per_venue={
            "binance": ["USDT/BTC", "BTC/ETH", "ETH/USDT"],
            "okx":     [...],
            "bybit":   [...],
        },
    )

    async with stream:
        await stream.run()  # blocks; runs the WS loop until cancelled

The detector reads from another task:
    snap = stream.snapshot()
    top_of_books = [
        TopOfBook(venue=v, book=b) for v, b in snap.items()
    ]
    triangles = detect_triangles(universe=top_of_books)

TESTING STRATEGY
----------------
At the unit-test layer we mock ccxt entirely (the existing exchanges
adapter is similarly tested). End-to-end smoke tests against a real
exchange are NOT in CI - they cost network time and are flaky. The
deployment verifies the WS path manually via docker logs.
"""
from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import ccxt.pro as ccxt_pro
import structlog

_log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Domain types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _OrderbookUpdate:
    """One internal-pipeline update event. Public to keep tests honest."""
    venue: str
    symbol: str
    bid: Decimal
    ask: Decimal


# ---------------------------------------------------------------------------
# Stream
# ---------------------------------------------------------------------------


class OrderbookStream:
    """Bridge ccxt WS to in-process state for the triangular detector.

    Threading model: apply_update() and snapshot() may be called from any
    thread. They are guarded by an RLock. The asyncio run() loop is the
    only writer; external readers (the detector task) call snapshot()
    from a different thread.
    """

    def __init__(
        self,
        venues: Iterable[str],
        symbols_per_venue: dict[str, list[str]],
        reconnect_sec: float = 5.0,
    ) -> None:
        venues = list(venues)
        if not venues:
            raise ValueError("OrderbookStream requires at least one venue")
        symbols_per_venue = dict(symbols_per_venue)
        unknown = set(symbols_per_venue) - set(venues)
        if unknown:
            raise ValueError(
                f"symbols_per_venue has venues not in venues list: {sorted(unknown)}"
            )

        self._venues = venues
        self._symbols_per_venue = {
            v: list(symbols_per_venue.get(v, [])) for v in venues
        }
        self._reconnect_sec = reconnect_sec
        # Internal state. We use Decimal for prices so the triangular
        # detector can do exact arithmetic; ccxt returns floats.
        # Lazily populated: a venue only enters _state when its first
        # update arrives. This keeps snapshot() minimal when nothing has
        # streamed yet.
        self._state: dict[str, dict[str, tuple[Decimal, Decimal]]] = {}
        self._venue_symbols = {
            v: set(self._symbols_per_venue[v]) for v in venues
        }
        # RLock = re-entrant, which is defensive: snapshot() from one
        # thread can recursively call apply_update() if a caller wants
        # to chain updates during a read.
        self._lock = threading.RLock()
        # ccxt clients are created lazily inside run().
        self._clients: dict[str, ccxt_pro.Exchange] = {}

    # ------------------------------------------------------------------
    # State I/O
    # ------------------------------------------------------------------

    def apply_update(self, update: _OrderbookUpdate) -> None:
        """Record a single (venue, symbol, bid, ask) update.

        Updates for symbols not in the configured universe are dropped.
        This prevents the in-memory state from ballooning if the venue
        pushes more symbols than we asked for.
        """
        with self._lock:
            if update.symbol not in self._venue_symbols.get(update.venue, set()):
                return
            per_venue = self._state.setdefault(update.venue, {})
            per_venue[update.symbol] = (update.bid, update.ask)

    def snapshot(self) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
        """Return a shallow copy of the current state. Safe to mutate."""
        with self._lock:
            return {
                venue: dict(per_symbol) for venue, per_symbol in self._state.items()
            }

    # ------------------------------------------------------------------
    # Parsing (ccxt -> internal)
    # ------------------------------------------------------------------

    def _extract_bid_ask(self, ob: dict) -> tuple[Decimal, Decimal] | None:
        """Convert one ccxt watch_order_book frame to Decimal (bid, ask).

        Returns None if the frame is malformed, for a symbol we don't
        expect (defensive: ccxt occasionally yields stale frames for
        symbols you didn't subscribe to), or for a venue that wasn't
        configured at construction.
        """
        try:
            symbol = ob.get("symbol")
            if not symbol:
                return None
            bids = ob.get("bids") or []
            asks = ob.get("asks") or []
            if not bids or not asks:
                return None
            # ccxt returns [price, size] per level; use top of book.
            bid = Decimal(str(bids[0][0]))
            ask = Decimal(str(asks[0][0]))
            if ask <= 0 or bid <= 0:
                return None
            # Drop frames for symbols we did not subscribe to. Cheap
            # defense-in-depth: apply_update() would also drop, but
            # doing it here avoids creating short-lived dict entries
            # for garbage frames.
            venue = ob.get("__venue")
            if venue is not None:
                if symbol not in self._venue_symbols.get(venue, set()):
                    return None
            return bid, ask
        except (InvalidOperation, ValueError, TypeError, IndexError):
            return None

    # ------------------------------------------------------------------
    # Async run loop
    # ------------------------------------------------------------------

    async def _get_client(self, venue: str):
        """Lazy ccxt client factory. Cached across reconnects.

        Uses ccxt.pro (the WebSocket-capable variant) instead of
        ccxt.async_support. The standard async client only supports
        fetch_order_book (REST polling); ccxt.pro is what exposes
        watchOrderBook / watchOrderBookForSymbols (WebSocket streams).
        """
        if venue in self._clients:
            return self._clients[venue]
        ex_class = getattr(ccxt_pro, venue, None)
        if ex_class is None:
            raise ValueError(f"ccxt.pro has no exchange {venue!r}")
        client = ex_class({"enableRateLimit": True})
        self._clients[venue] = client
        return client

    async def _run_one(self, venue: str) -> None:
        """Drive one venue's WS forever (modulo reconnect)."""
        client = await self._get_client(venue)
        symbols = self._symbols_per_venue.get(venue, [])
        # ccxt watch_order_book for a list of symbols iterates internally,
        # yielding one frame per update. We subscribe to all at once.
        queue: asyncio.Queue = asyncio.Queue(maxsize=1024)
        stop = asyncio.Event()

        async def consumer():
            # Drive ccxt.watch_order_book_for_symbols and push frames to the queue.
            # Use the plural form (watchOrderBookForSymbols) because:
            #   - ccxt.pro is implemented via watchOrderBookForSymbols (the
            #     underlying WS topic subscribes to N symbols at once).
            #   - watchOrderBook (singular) is not implemented in ccxt.pro
            #     for derivatives exchanges; the singular form exists only
            #     in the standard async client (which we don't use here).
            try:
                while not stop.is_set():
                    ob = await client.watch_order_book_for_symbols(symbols)
                    await queue.put(ob)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _log.warning(
                    "orderbook_stream.subscribe_error",
                    venue=venue, error=str(e),
                )
                # Forward to the dispatcher so it can decide retry.
                await queue.put({"_error": e})

        async def dispatcher():
            while not stop.is_set():
                ob = await queue.get()
                if isinstance(ob, dict) and ob.get("_error") is not None:
                    # Surface as exception to abort the outer loop.
                    raise ob["_error"]
                parsed = self._extract_bid_ask(ob)
                if parsed is None:
                    continue
                bid, ask = parsed
                self.apply_update(_OrderbookUpdate(
                    venue=venue, symbol=ob.get("symbol", ""),
                    bid=bid, ask=ask,
                ))

        consumer_task = asyncio.create_task(consumer())
        dispatcher_task = asyncio.create_task(dispatcher())
        try:
            # Wait for either to fail or cancel.
            await consumer_task
        finally:
            stop.set()
            consumer_task.cancel()
            dispatcher_task.cancel()
            await asyncio.gather(consumer_task, dispatcher_task, return_exceptions=True)

    async def run(self) -> None:
        """Forever-loop: keep WS subscribers alive, reconnect on errors.

        The loop never exits voluntarily - cancel the asyncio task to
        stop it.
        """
        while True:
            for venue in self._venues:
                try:
                    await self._run_one(venue)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    _log.warning(
                        "orderbook_stream.venue_error",
                        venue=venue, error=str(e),
                    )
                    await asyncio.sleep(self._reconnect_sec)

    async def __aenter__(self) -> OrderbookStream:
        """Async-context-manager protocol. The stream does NOT call run()
        automatically; the caller drives run() so lifecycle is explicit."""
        return self

    async def __aexit__(self, *_args) -> None:
        """Cleanup: close any open ccxt clients (best-effort)."""
        for venue, client in list(self._clients.items()):
            try:
                await client.close()
            except Exception as e:
                _log.warning(
                    "orderbook_stream.close_error", venue=venue, error=str(e),
                )
        self._clients.clear()


__all__ = [
    "OrderbookStream",
]
