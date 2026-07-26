"""
Scanner service -- Fase 2 (CryptoFundingArb core ported) + Fase 8.6.A filter chain.

The real funding-rate scanner: connects to multiple venues via ccxt,
discovers the tradable universe, fetches funding snapshots in bulk where
available (with a threaded per-symbol fallback for venues that lack it),
ranks opportunities by net APR after round-trip costs, runs the resulting
shortlist through the BrokeBot entry-filter chain (signal_filters), and
persists + publishes only the survivors.

The Phase 1 stub (Binance-only, synthetic cross-venue) is replaced by
calling into :func:`app.core.scanner.scan`, which orchestrates the full
multi-venue fetch + ranking pipeline. The scanner then translates the
immutable :dataclass:`app.core.models.Opportunity` objects to the
SQLAlchemy ``Opportunity`` row (see :mod:`app.models`), runs the entry
filter chain (see :mod:`app.services.signal_filters`), and persists the
opportunities that survive every rule.

The public function :func:`scan_once` keeps the same signature as Phase 1
(returns an int = number of opportunities persisted) so the run_scanner
script and the lifespan integration need no changes.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis
import structlog

from app.core.config import settings
from app.core.models import Opportunity as CoreOpportunity
from app.core.scan_config import ScanConfig
from app.core.scanner import scan as core_scan
from app.core.settings_compat import build_scan_config  # see note below
from app.metrics import (
    OPPORTUNITIES_PUBLISHED_TOTAL,
    OPPORTUNITIES_SCANNED_TOTAL,
    SIGNAL_FILTER_ACCEPTED_TOTAL,
    SIGNAL_FILTER_REJECTED_TOTAL,
)
from app.models import (
    Opportunity,
    OpportunityStatus,
    db,
)
from app.services.live_providers import build_live_providers
from app.services.signal_filters import FilterContext, apply_entry_filters
from app.services.signal_generator import SignalConfig


def _window_for_interval(interval_hours: int) -> tuple[int, int]:
    """Adapt the BrokeBot 10-90 min funding-window to the venue cadence.

    The BrokeBot defaults assume ~1h funding cycles. For 8h venues
    (Binance/Bybit/OKX) the funding event happens every 8h on a fixed
    UTC schedule. We want the entry window to cover the last ~25% of
    the cycle (i.e. inside the last 2h before funding) rather than a
    fixed 90 min. For 1h venues (Hyperliquid/Kraken) we keep the
    BrokeBot default 10-90 min.
    """
    if interval_hours <= 1:
        return (10, 90)
    if interval_hours <= 4:
        return (10, 180)
    return (10, 360)  # 6h window for 8h venues — covers the back half

log = structlog.get_logger(__name__)

# Single source of truth for the Redis channel name. Must match the
# subscriber in app.api.websocket.
CHANNEL = "opportunities:new"

# Cap on opportunities persisted per scan iteration. Mirrors
# ScanConfig.top_n but applied at the persistence boundary so a misconfigured
# scanner still doesn't write thousands of rows.
#
# Lowered to 10 from 50 (2026-07-22) because the entry-filter chain
# (Fase 8.6.A) fetches 15m candles for every opp (long + short leg).
# 50 opps = 100 candle requests @ ~1s each = ~100s of wall-clock, well
# over the 60s SCANNER_INTERVAL_SECONDS. Re-tune upward once we add
# bulk OHLCV fetches or per-venue caching.
MAX_PERSISTED_PER_SCAN = 10


def _core_opp_to_db_opp(c: CoreOpportunity) -> Opportunity:
    """Translate a CryptoFundingArb :class:`Opportunity` (frozen dataclass) to
    a SQLAlchemy :class:`Opportunity` (mutable ORM row ready to persist).

    Mapping:
        - ``base``            -> ``asset``
        - ``long_exchange``   -> ``long_venue`` (ccxt id)
        - ``short_exchange``  -> ``short_venue``
        - the per-venue symbols are reconstructed as ``"<BASE>/<SETTLE>:<SETTLE>"``
          which matches the ccxt unified symbol format used everywhere else
          in the app (e.g. "BTC/USDT:USDT").
    """
    long_symbol = f"{c.base}/{c.long_settle}:{c.long_settle}"
    short_symbol = f"{c.base}/{c.short_settle}:{c.short_settle}"
    return Opportunity(
        asset=c.base,
        long_venue=c.long_exchange,
        short_venue=c.short_exchange,
        long_symbol=long_symbol,
        short_symbol=short_symbol,
        long_funding_rate=Decimal(str(c.long_apr)) / Decimal("100"),  # back to fraction
        short_funding_rate=Decimal(str(c.short_apr)) / Decimal("100"),
        spread_pct=Decimal(str(c.gross_apr)),
        net_apr_pct=Decimal(str(c.net_apr)),
        min_volume_usd=Decimal(str(c.min_quote_volume)),
        status=OpportunityStatus.NEW,
        expires_at=datetime.now(UTC).replace(microsecond=0) + timedelta(hours=8),
    )


def opportunity_to_publish_dict(opp: Opportunity) -> dict[str, Any]:
    """Convert a DB Opportunity to the JSON we publish on Redis and over WS.

    Numeric fields are emitted as ``float`` so the frontend (which types
    them as ``number`` in ``Opportunity``) renders them directly. This
    matches the shape returned by the HTTP endpoint /api/opportunities.
    """
    return {
        "id": opp.id,
        "asset": opp.asset,
        "long_venue": opp.long_venue,
        "short_venue": opp.short_venue,
        "long_symbol": opp.long_symbol,
        "short_symbol": opp.short_symbol,
        "long_funding_rate": float(opp.long_funding_rate),
        "short_funding_rate": float(opp.short_funding_rate),
        "spread_pct": float(opp.spread_pct),
        "net_apr_pct": float(opp.net_apr_pct),
        "min_volume_usd": float(opp.min_volume_usd),
        "status": str(opp.status),
        "detected_at": opp.created_at.isoformat() if opp.created_at else None,
        "expires_at": opp.expires_at.isoformat() if opp.expires_at else None,
    }


async def persist_and_publish(opp: Opportunity, redis_client: aioredis.Redis | None) -> None:
    """Persist the opportunity to DB and publish to Redis (best-effort)."""
    try:
        async with db.session_factory() as session:
            session.add(opp)
            await session.commit()
            await session.refresh(opp)
        log.info("scanner.opportunity.persisted", id=opp.id, asset=opp.asset)
    except Exception as e:
        log.warning("scanner.opportunity.persist_failed", error=str(e), asset=opp.asset)
        return

    if redis_client is None:
        return
    try:
        payload = json.dumps(opportunity_to_publish_dict(opp), default=str)
        await redis_client.publish(CHANNEL, payload)
        # Prometheus counter (Fase 6.2): published means a fresh
        # opportunity made it through DB + Redis fan-out. Asset label
        # gives per-asset breakdown in Grafana.
        OPPORTUNITIES_PUBLISHED_TOTAL.labels(asset=opp.asset).inc()
        log.info("scanner.opportunity.published", id=opp.id, channel=CHANNEL)
    except Exception as e:
        log.warning("scanner.opportunity.publish_failed", error=str(e), id=opp.id)


async def scan_once() -> int:
    """One scan iteration. Returns the number of opportunities persisted."""
    redis_client: aioredis.Redis | None = None
    try:
        redis_client = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    except Exception as e:
        log.warning("scanner.redis.connect_failed", error=str(e))

    # Build the CryptoFundingArb ScanConfig from our Pydantic settings.
    config: ScanConfig = build_scan_config()

    # Delegate the fetch + rank to the ported core.
    try:
        result = await asyncio.to_thread(core_scan, config)
    except Exception as e:
        log.warning("scanner.core_scan_failed", error=str(e))
        return 0

    log.info(
        "scanner.core.done",
        opportunities=len(result.opportunities),
        snapshots=len(result.snapshots),
        scanned=result.scanned_exchanges,
        failed=result.failed_exchanges,
        duration_s=round(result.duration_seconds, 2),
    )

    # Prometheus counter (Fase 6.2): one increment per venue per scan
    # iteration, so the scrape can plot scan rate per venue.
    for venue in result.scanned_exchanges:
        OPPORTUNITIES_SCANNED_TOTAL.labels(venue=venue).inc()

    # ---- Run the entry-filter chain (Fase 8.6.A) ----
    # Pre-fetch 15m candles for every opportunity's long+short leg in
    # parallel, then evaluate the BrokeBot signal pipeline.
    shortlist = result.opportunities[:MAX_PERSISTED_PER_SCAN]
    accepted, rejected = await _filter_shortlist(shortlist)

    for opp, reasons in rejected:
        # The first reason is the failing rule; record it for Prometheus.
        first_reason = reasons[0] if reasons else "unknown"
        SIGNAL_FILTER_REJECTED_TOTAL.labels(reason=first_reason).inc()
        log.info(
            "scanner.opportunity.rejected",
            asset=opp.base,
            long_venue=opp.long_exchange,
            short_venue=opp.short_exchange,
            reason=first_reason,
            all_reasons=reasons,
            net_apr_pct=round(opp.net_apr, 2),
            long_apr=round(opp.long_apr, 2),
            short_apr=round(opp.short_apr, 2),
        )

    # Persist + publish only the accepted opportunities.
    count = 0
    for opp, side, reasons in accepted:
        db_opp = _core_opp_to_db_opp(opp)
        log.info(
            "scanner.opportunity.detected",
            asset=db_opp.asset,
            long_venue=db_opp.long_venue,
            short_venue=db_opp.short_venue,
            side=side,
            net_apr_pct=str(db_opp.net_apr_pct.quantize(Decimal("0.01"))),
            reasons=reasons,
        )
        await persist_and_publish(db_opp, redis_client)
        SIGNAL_FILTER_ACCEPTED_TOTAL.labels(
            venue_pair=f"{opp.long_exchange}-{opp.short_exchange}"
        ).inc()
        count += 1
    return count


async def _filter_shortlist(
    shortlist: tuple[CoreOpportunity, ...],
) -> tuple[
    list[tuple[CoreOpportunity, str, list[str]]],
    list[tuple[CoreOpportunity, list[str]]],
]:
    """Run :func:`apply_entry_filters` against live providers.

    Returns ``(accepted, rejected)`` after evaluating each opportunity
    with the BrokeBot entry-filter chain. Pre-fetches candles in
    parallel for performance.
    """
    if not shortlist:
        return ([], [])

    providers = build_live_providers()

    # Pre-fetch all candles in parallel (long + short per opp). Wrap each
    # coroutine in a Task so we can both ``await`` the gather and read
    # ``.result()`` afterwards (coroutines don't have ``.result()``).
    candle_tasks: list[tuple[CoreOpportunity, str, asyncio.Task[list[dict]]]] = []
    for opp in shortlist:
        long_symbol = f"{opp.base}/{opp.long_settle}:{opp.long_settle}"
        short_symbol = f"{opp.base}/{opp.short_settle}:{opp.short_settle}"
        candle_tasks.append((
            opp, "long",
            asyncio.create_task(
                providers.get_candles_15m(opp.long_exchange, long_symbol)
            ),
        ))
        candle_tasks.append((
            opp, "short",
            asyncio.create_task(
                providers.get_candles_15m(opp.short_exchange, short_symbol)
            ),
        ))
    await asyncio.gather(*(t[2] for t in candle_tasks), return_exceptions=True)

    # Build a candle lookup table so the FilterContext can resolve
    # (venue, symbol) without async hops.
    candle_cache: dict[tuple[str, str], list[dict]] = {}
    for opp, leg, task in candle_tasks:
        symbol = (
            f"{opp.base}/{opp.long_settle}:{opp.long_settle}"
            if leg == "long"
            else f"{opp.base}/{opp.short_settle}:{opp.short_settle}"
        )
        venue = opp.long_exchange if leg == "long" else opp.short_exchange
        try:
            candles = task.result()
        except BaseException as exc:
            log.warning(
                "candles.task_failed",
                venue=venue, symbol=symbol, error=str(exc),
            )
            candles = []
        candle_cache[(venue, symbol)] = candles or []

    def _candles_provider(venue: str, symbol: str) -> list[dict]:
        return candle_cache.get((venue, symbol), [])

    # Pick the window max from the interval of the *long* leg (the leg
    # whose funding cycle we are about to pay). Both legs usually share
    # the same cadence in practice; for cross-currency pairs (USDT vs
    # USDC settles) the long leg is the canonical anchor.
    interval_hours = 8
    if shortlist:
        first = shortlist[0]
        # ``Opportunity`` carries interval_hours (Fase 8.6.A addition).
        interval_hours = int(getattr(first, "interval_hours", 8) or 8)
    win_min, win_max = _window_for_interval(interval_hours)
    ctx = FilterContext(
        get_candles_15m=_candles_provider,
        get_mark_pair=providers.get_mark_pair,
        mins_to_funding=providers.mins_to_funding,
        signal_config=SignalConfig(
            funding_window_min_minutes=win_min,
            funding_window_max_minutes=win_max,
        ),
        min_apr_pct=float(settings.SCANNER_MIN_SPREAD_PCT),
    )

    return apply_entry_filters(shortlist, ctx)


async def run_loop(stop_after: int | None = 1) -> None:
    """Run the scanner in a loop. For Fase 1 we do stop_after=1 by default.

    Args:
        stop_after: if set, run exactly this many iterations and return.
                     If None, loop forever (for the production daemon).
    """
    log.info(
        "scanner.start",
        env=settings.APP_ENV,
        dry_run=settings.DRY_RUN,
        interval_s=settings.SCANNER_INTERVAL_SECONDS,
    )
    iterations = 0
    interval = float(settings.SCANNER_INTERVAL_SECONDS)
    while True:
        iterations += 1
        try:
            count = await scan_once()
            log.info("scanner.iteration.done", iteration=iterations, opportunities_persisted=count)
        except Exception as e:
            log.warning("scanner.iteration.error", iteration=iterations, error=str(e))
        if stop_after is not None and iterations >= stop_after:
            break
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            log.info("scanner.loop.cancelled", iteration=iterations)
            raise


__all__ = [
    "scan_once",
    "run_loop",
    "opportunity_to_publish_dict",
    "persist_and_publish",
    "CHANNEL",
]
