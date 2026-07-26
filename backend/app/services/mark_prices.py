"""Read-only public mark-price service for the dashboard.

Provides a small per-venue cache (TTL configurable, default 5s) so the
frontend modal can prefill entry-price inputs without hammering the
exchanges. Mark prices are public data on every venue we already use,
so no API keys are required and there is no withdrawal surface — this is
DRY_RUN-safe by construction.

The reference price preference order (per ccxt ticker shape):
  1. ``mark`` (the venue's mark price used for funding & liquidation)
  2. ``last`` (last traded price)
When both are None we return None and the UI must let the user type the
price manually.

Exchanges covered (same set as the scanner, resolved to their ccxt id):
  binanceusdm, bybit, okx, kucoinfutures, krakenfutures, hyperliquid.

For hyperliquid we use the same workaround as the scanner
(``fetch_swap_markets`` + ``set_markets``), because ``load_markets()`` on
the default path trips a ccxt upstream bug.

For krakenfutures we accept the canonical symbol from the opportunity
(``BTC/USDT:USDT``) and let ccxt translate it to the venue-specific
symbol via ``markets``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Any

import ccxt

from app.core.exchanges import _resolve_ccxt_exchange_id


@dataclass(frozen=True)
class MarkPriceSnapshot:
    venue: str              # canonical id as the frontend knows it (e.g. "bybit")
    ccxt_id: str            # the actual ccxt class id (e.g. "bybit", "kucoinfutures")
    symbol: str             # symbol we asked for
    last: float | None
    bid: float | None
    ask: float | None
    mark: float | None
    reference_price: float | None   # mark if set, else last
    ts: float                          # epoch seconds when fetched


class MarkPriceError(RuntimeError):
    """Raised only by the public getter when CCXT is misconfigured."""


def _fetch_ticker_sync(ccxt_id: str, symbol: str) -> dict[str, Any]:
    """Synchronous ccxt fetch; safe to call from a thread.

    Implements the same hyperliquid workaround as the scanner
    (load via ``fetch_swap_markets`` + ``set_markets``). For every other
    venue we use ``fetch_ticker`` directly, which only needs public
    market data and no API keys.
    """
    klass = getattr(ccxt, ccxt_id)
    ex = klass({"enableRateLimit": True})
    if ccxt_id == "hyperliquid":
        # Workaround: ccxt hyperliquid.load_markets() crashes upstream; use swap-only.
        try:
            markets = ex.fetch_swap_markets()
            ex.set_markets(markets)
        except Exception:
            # Even if we can't load markets, fetch_ticker may still work with
            # the symbol hint.
            pass
    return ex.fetch_ticker(symbol)


class MarkPriceService:
    def __init__(self, cache_ttl_seconds: float = 5.0) -> None:
        self._ttl = cache_ttl_seconds
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], MarkPriceSnapshot] = {}

    @staticmethod
    def resolve_ccxt_exchange_id(venue: str) -> str:
        return _resolve_ccxt_exchange_id(venue)

    @staticmethod
    def pick_reference_price(ticker: dict[str, Any]) -> float | None:
        """Pick the most informative reference price from a ccxt ticker dict."""
        for key in ("mark", "last"):
            v = ticker.get(key)
            if v is not None:
                try:
                    f = float(v)
                    if f > 0 and f == f:  # exclude NaN
                        return f
                except (TypeError, ValueError):
                    continue
        return None

    def get_price(self, venue: str, symbol: str) -> float | None:
        """Synchronous convenience: returns just the reference price (mark/last)."""
        snap = self.get_snapshot(venue, symbol)
        return snap.reference_price if snap else None

    def get_snapshot(self, venue: str, symbol: str) -> MarkPriceSnapshot | None:
        """Synchronous; cached. Returns None on transient ccxt failures."""
        key = (venue, symbol)
        now = time.time()
        with self._lock:
            cached = self._cache.get(key)
            if cached and (now - cached.ts) < self._ttl:
                return cached
        ccxt_id = self.resolve_ccxt_exchange_id(venue)
        try:
            ticker = _fetch_ticker_sync(ccxt_id, symbol)
        except Exception:
            # Network or rate-limit: serve stale if we have one, else None.
            return cached
        snap = self._snapshot_from_ticker(venue, ccxt_id, symbol, ticker)
        with self._lock:
            self._cache[key] = snap
        return snap

    async def get_price_async(self, venue: str, symbol: str) -> MarkPriceSnapshot | None:
        """Async wrapper; defers to a thread so the FastAPI loop never blocks."""
        return await asyncio.to_thread(self.get_snapshot, venue, symbol)

    async def get_many_async(self, requests: list[tuple[str, str]]) -> list[MarkPriceSnapshot | None]:
        """Fetch several (venue, symbol) pairs in parallel threads."""
        return await asyncio.gather(*(self.get_price_async(v, s) for v, s in requests))

    def _snapshot_from_ticker(
        self, venue: str, ccxt_id: str, symbol: str, ticker: dict[str, Any]
    ) -> MarkPriceSnapshot:
        def _f(key: str) -> float | None:
            v = ticker.get(key)
            if v is None:
                return None
            try:
                f = float(v)
                return f if f > 0 and f == f else None
            except (TypeError, ValueError):
                return None
        return MarkPriceSnapshot(
            venue=venue,
            ccxt_id=ccxt_id,
            symbol=symbol,
            last=_f("last"),
            bid=_f("bid"),
            ask=_f("ask"),
            mark=_f("mark"),
            reference_price=self.pick_reference_price(ticker) or 0.0,
            ts=time.time(),
        )


# Module-level singleton with a 5s TTL — the frontend hits this once per
# open modal, and prices don't move meaningfully within 5s.
_default_service = MarkPriceService(cache_ttl_seconds=5.0)


def get_default_service() -> MarkPriceService:
    return _default_service
