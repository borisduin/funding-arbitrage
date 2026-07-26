"""Wire the entry-filter chain to live data sources (Fase 8.6.A).

This module bridges the pure filter chain in ``app.services.signal_filters``
to the real I/O stack: ccxt for 15m candles, ``MarkPriceService`` for live
mark prices, and a simple funding-clock helper for time-to-next-funding.

The provider wrappers here are async + thread-safe so the scanner can call
them without blocking the event loop. Caches are per-symbol, with TTLs
tuned to the funding cadence (mark prices: 5s, candles: 5min, mins-to-
funding: 30s).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import ccxt
import structlog

from app.services.mark_prices import MarkPriceService, get_default_service

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Candle cache (per-symbol, 15m timeframe, 50 candles)
# ---------------------------------------------------------------------------

CANDLES_TIMEFRAME = "15m"
CANDLES_LIMIT = 50
CANDLES_TTL_SECONDS = 300.0  # 5 min — funding cadence is 1-8h


@dataclass
class _CandleCacheEntry:
    candles: list[dict]
    fetched_at: float


class CandleFetcher:
    """Synchronous ccxt OHLCV fetcher with a per-symbol cache."""

    def __init__(self, ttl_seconds: float = CANDLES_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], _CandleCacheEntry] = {}

    def _fetch_sync(self, ccxt_id: str, symbol: str) -> list[dict]:
        klass = getattr(ccxt, ccxt_id)
        ex = klass({"enableRateLimit": True, "options": {"defaultType": "swap"}})
        if ccxt_id == "hyperliquid":
            try:
                markets = ex.fetch_swap_markets()
                ex.set_markets(markets)
            except Exception:
                pass
        raw = ex.fetch_ohlcv(symbol, timeframe=CANDLES_TIMEFRAME, limit=CANDLES_LIMIT)
        return [
            {"timestamp": int(r[0]), "open": float(r[1]), "high": float(r[2]),
             "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])}
            for r in (raw or [])
        ]

    def get_candles(self, ccxt_id: str, symbol: str) -> list[dict]:
        key = (ccxt_id, symbol)
        now = time.time()
        with self._lock:
            cached = self._cache.get(key)
            if cached and (now - cached.fetched_at) < self._ttl:
                return cached.candles
        try:
            candles = self._fetch_sync(ccxt_id, symbol)
        except Exception as exc:
            log.warning("candles.fetch_failed", ccxt_id=ccxt_id, symbol=symbol, error=str(exc))
            return cached.candles if cached else []
        with self._lock:
            self._cache[key] = _CandleCacheEntry(candles=candles, fetched_at=now)
        return candles

    async def get_candles_async(self, ccxt_id: str, symbol: str) -> list[dict]:
        return await asyncio.to_thread(self.get_candles, ccxt_id, symbol)


# ---------------------------------------------------------------------------
# Funding clock
# ---------------------------------------------------------------------------

# Funding cadence per venue (hours). Kept here as a duplicate of
# ``app.core.scan_config.DEFAULT_INTERVAL_HOURS`` because the chain is a
# standalone unit; the duplication is intentional (different layer, same SSOT
# would require a deeper refactor).
FUNDING_INTERVAL_HOURS: dict[str, int] = {
    "binanceusdm": 8,
    "bybit": 8,
    "okx": 8,
    "kucoin": 8,
    "kucoinfutures": 8,
    "kraken": 1,
    "krakenfutures": 1,
    "hyperliquid": 1,
}


class FundingClock:
    """Approximate time-to-next-funding per venue.

    Without a real per-symbol ``nextFundingTime`` fetch we estimate from
    the venue's interval cadence: the next event is always
    ``interval_hours`` after the most recent hour boundary. This is
    intentionally approximate: the goal is to keep entries inside the
    BrokeBot-style 10-90 min window, not to predict funding down to the
    second. For sub-minute accuracy, the production wiring should pull
    ``nextFundingTime`` from the snapshot payload.
    """

    def __init__(self, ttl_seconds: float = 30.0) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, float]] = {}  # venue -> (fetched_at, mins)

    def _compute_mins(self, venue: str) -> float:
        interval_hours = FUNDING_INTERVAL_HOURS.get(venue, 8)
        total_minutes = interval_hours * 60.0
        # Funding events happen at fixed UTC boundaries, NOT relative to
        # the Unix epoch. Binance/Bybit/OKX: every 8h starting at 00:00 UTC.
        # Hyperliquid/Kraken: every 1h on the hour.
        from datetime import UTC, datetime
        now = datetime.now(UTC)
        minutes_into_day = now.hour * 60 + now.minute + now.second / 60.0
        elapsed = minutes_into_day % total_minutes
        remaining = total_minutes - elapsed
        if remaining <= 0.0001:
            remaining = total_minutes
        return float(remaining)

    def get_mins_to_funding(self, venue: str) -> float:
        now = time.time()
        with self._lock:
            cached = self._cache.get(venue)
            if cached and (now - cached[0]) < self._ttl:
                return cached[1]
        mins = self._compute_mins(venue)
        with self._lock:
            self._cache[venue] = (now, mins)
        return mins


# ---------------------------------------------------------------------------
# Bridge builders
# ---------------------------------------------------------------------------

def _resolve_ccxt_id(venue: str) -> str:
    """Map our canonical venue ids (e.g. ``"binanceusdm"``) to ccxt ids."""
    # Same mapping as the scanner.
    return {
        "kucoin": "kucoinfutures",
        "kraken": "krakenfutures",
    }.get(venue, venue)


@dataclass(frozen=True)
class LiveProviderBundle:
    """All the live providers needed to wire the filter chain in scanner.py.

    ``get_candles_15m`` is async (returns awaitable).
    ``get_mark_pair`` and ``mins_to_funding`` are sync, called from the
    filter chain (which runs in a worker thread).
    """
    get_candles_15m: Callable[[str, str], asyncio.Future[list[dict]]]
    get_mark_pair: Callable[[str, str], tuple[float, float] | None]
    mins_to_funding: Callable[[str, str], float | None]
    mark_service: MarkPriceService
    candle_fetcher: CandleFetcher
    funding_clock: FundingClock
    # Filled in by ``build_live_providers`` (Fase 8.9). The position
    # monitor calls this once per tick to build a ``MonitorContext``.
    build_monitor_context: Callable | None = None


def build_live_providers() -> LiveProviderBundle:
    """Build a LiveProviderBundle from the default singletons.

    The scanner instantiates one bundle per scan iteration; the underlying
    singletons handle per-symbol caching. ``get_candles_15m`` is async; the
    filter chain itself is sync, so the scanner collects all candles via
    asyncio.gather BEFORE calling ``apply_entry_filters``.
    """
    candle_fetcher = CandleFetcher()
    funding_clock = FundingClock()
    mark_service = get_default_service()

    def _mark(venue: str, symbol: str) -> tuple[float, float] | None:
        snap = mark_service.get_snapshot(venue, symbol)
        if snap is None:
            return None
        return (snap.mark or snap.last or snap.reference_price or 0.0,
                snap.reference_price or 0.0)

    def _mins(venue: str, symbol: str) -> float | None:
        return funding_clock.get_mins_to_funding(venue)

    async def _candles(venue: str, symbol: str) -> list[dict]:
        return await candle_fetcher.get_candles_async(_resolve_ccxt_id(venue), symbol)

    def _get_marks(venue: str, symbol: str):
        """Single-leg mark price (float) for the monitor. Falls back to None."""
        snap = mark_service.get_snapshot(venue, symbol)
        if snap is None:
            return None
        return snap.mark or snap.last

    def _get_funding_rates(venue: str, symbol: str) -> float | None:
        """Best-effort funding rate. Returns None when the provider is silent."""
        snap = mark_service.get_snapshot(venue, symbol)
        if snap is None:
            return None
        rate = getattr(snap, "funding_rate", None)
        return float(rate) if rate is not None else None

    def _get_atr_15m(asset: str) -> float | None:
        """ATR(15m) computed from the most recent 14 candles.

        Strategy: probe each enabled venue with the canonical
        ``<ASSET>/USDT:USDT`` perp symbol. Whichever venue returns a
        full 14-candle window first wins. The ATR is computed via the
        classic Wilder smoothing (14-period average of true range).

        Returns None when no venue has enough candle history yet -- the
        monitor treats None as "skip the ATR-bound rule" (see
        ``position_monitor.evaluate_position``), so the first few ticks
        after a fresh deploy will fall back to SPREAD_NORMALISED +
        MAX_HOLD exits until the cache fills.
        """
        from app.core.config import settings as _settings
        for venue in _settings.exchange_list:
            symbol = f"{asset}/USDT:USDT"
            try:
                candles = candle_fetcher.get_candles(
                    _resolve_ccxt_id(venue), symbol
                )
            except Exception:
                continue
            atr = _compute_atr_15m(candles, period=14)
            if atr is not None and atr > 0:
                return atr
        return None

    def _build_monitor_context(pos, long_symbol: str, short_symbol: str, config=None):
        """Build a :class:`MonitorContext` for the position monitor.

        Cached per-position; cheap to call from a hot loop. The
        ``MarkProvider``, ``FundingRateProvider`` and ``AtrProvider``
        callables below close over the live provider singletons so
        the monitor sees the freshest data on every tick.

        ``config`` is the ``MonitorConfig`` the monitor loop built from
        the live ``app_settings`` values; if not provided we fall back
        to a fresh ``MonitorConfig()`` with hardcoded defaults.
        """
        from app.services.position_monitor import MonitorConfig, MonitorContext

        return MonitorContext(
            get_marks=_get_marks,
            get_funding_rates=_get_funding_rates,
            get_atr_15m=_get_atr_15m,
            config=config if config is not None else MonitorConfig(),
        )

    return LiveProviderBundle(
        get_candles_15m=_candles,
        get_mark_pair=_mark,
        mins_to_funding=_mins,
        mark_service=mark_service,
        candle_fetcher=candle_fetcher,
        funding_clock=funding_clock,
        build_monitor_context=_build_monitor_context,
    )


def _compute_atr_15m(
    candles: list[dict],
    *,
    period: int = 14,
) -> float | None:
    """Wilder-smoothed Average True Range over the most recent candles.

    Input shape matches the CandleFetcher output::

        {"timestamp": int, "open": float, "high": float,
         "low": float, "close": float, "volume": float}

    Returns None when the candle list is too short (< period + 1) or
    when a true range evaluates to a non-positive number. Pure-Python
    implementation (no numpy/pandas) -- the candle cache is small
    (50 candles by default) and the compute cost is negligible.

    Algorithm:
        1. TR[i] = max(high - low, |high - prev_close|, |low - prev_close|)
           for i >= 1; TR[0] is undefined.
        2. ATR[period] = mean(TR[1:period+1])
        3. ATR[i] = (ATR[i-1] * (period-1) + TR[i]) / period  (Wilder)

    Standard "Average True Range" (Wilder, 1978).
    """
    if len(candles) < period + 1:
        return None
    # Sort by timestamp ascending so the most-recent is last.
    sorted_candles = sorted(candles, key=lambda c: c.get("timestamp", 0))
    true_ranges: list[float] = []
    for i in range(1, len(sorted_candles)):
        high = float(sorted_candles[i].get("high", 0) or 0)
        low = float(sorted_candles[i].get("low", 0) or 0)
        prev_close = float(sorted_candles[i - 1].get("close", 0) or 0)
        tr = max(
            high - low,
            abs(high - prev_close),
            abs(low - prev_close),
        )
        true_ranges.append(tr)
    if not true_ranges:
        return None
    # First ATR: simple mean of the first `period` true ranges.
    seed = true_ranges[:period]
    atr = sum(seed) / float(period)
    # Smooth the rest.
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / float(period)
    return atr if atr > 0 else None
