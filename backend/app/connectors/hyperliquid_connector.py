"""
Hyperliquid connector -- native WebSocket.

Why native instead of ccxt?
    - ccxt uses REST polling, which adds latency to the funding-rate snapshot.
    - Hyperliquid publishes funding updates on a public WebSocket feed that
      delivers sub-100ms updates without per-call rate limits.
    - For a tool that aims for <100ms end-to-end (Boris's requirement),
      WebSocket is required.

Source: adapted from rustjesty/hyperliquid-drift-arbitrage-bot
(rustjesty/connectors/hyperliquid_connector.py, MIT).

API reference:
    https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api

Two feeds:
    1. info endpoint (REST, snapshot): POST https://api.hyperliquid.xyz/info
       Used to bootstrap the universe of perpetuals + asset metadata.
    2. WebSocket: wss://api.hyperliquid.xyz/ws
       Subscribe to allMids for live mid prices (used to compute basis vs perp).

Conventions (match CryptoFundingArb fundingarb/):
    - All dataclasses are frozen and immutable.
    - All percentages use Decimal, not float (rounding errors compound).
    - Symbols are uppercase ("BTC", not "btc"). Perp suffix is implicit (no "PERP").
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal

import websockets

from app.core.config import settings

log = logging.getLogger(__name__)


# ============================================================
# Data classes
# ============================================================

@dataclass(frozen=True)
class HyperliquidAsset:
    """Metadata for a single Hyperliquid perpetual."""
    symbol: str              # e.g. "BTC"
    mark_price: Decimal
    funding_rate: Decimal     # current funding rate (per hour, since HL funding is hourly)
    next_funding_at_ms: int  # unix ms timestamp
    open_interest: Decimal


@dataclass(frozen=True)
class HyperliquidFundingSnapshot:
    """A point-in-time view of funding for all subscribed assets."""
    taken_at: float                  # time.time()
    assets: dict[str, HyperliquidAsset]  # symbol -> asset


# ============================================================
# Connector
# ============================================================

class HyperliquidConnector:
    """
    Native Hyperliquid WebSocket + REST connector.

    Public methods only (no trading in Fase 1). For live trading, this is
    paired with the signed `exchange` endpoint -- see Fase 3.

    Usage:
        hl = HyperliquidConnector()
        await hl.start()
        async for snap in hl.funding_stream():
            for symbol, asset in snap.assets.items():
                if asset.funding_rate > Decimal("0.0001"):
                    log.info("hl.funding", symbol=symbol, rate=str(asset.funding_rate))
        await hl.close()
    """

    INFO_URL = "https://api.hyperliquid.xyz/info"
    WS_URL_DEFAULT = "wss://api.hyperliquid.xyz/ws"

    def __init__(self, ws_url: str | None = None) -> None:
        self._ws_url = ws_url or settings.HYPERLIQUID_WS_URL or self.WS_URL_DEFAULT
        self._ws: websockets.WebSocketClientProtocol | None = None
        self._all_mids: dict[str, Decimal] = {}
        self._meta: dict = {}
        self._ctxes: list[dict] = []
        self._universe_symbols: list[str] = []
        self._connected = False
        self._lock = asyncio.Lock()

    # ---- Connection lifecycle ----

    async def start(self) -> None:
        """Fetch metadata, open WS, subscribe to allMids. Idempotent."""
        async with self._lock:
            if self._connected:
                return
            await self._fetch_meta()
            await self._connect_ws()
            self._connected = True
            log.info("hl.connected", ws=self._ws_url, universe_size=len(self._universe_symbols))

    async def close(self) -> None:
        async with self._lock:
            if self._ws is not None:
                await self._ws.close()
                self._ws = None
            self._connected = False

    # ---- Public REST ----

    async def _fetch_meta(self) -> None:
        """Bootstrap: fetch universe + asset contexts (mark price, funding, OI)."""
        import httpx
        async with httpx.AsyncClient(timeout=15.0) as client:
            # Universe (asset metadata).
            r = await client.post(self.INFO_URL, json={"type": "meta"})
            r.raise_for_status()
            self._meta = r.json()
            self._universe_symbols = [a["name"] for a in self._meta.get("universe", [])]

            # Asset contexts (mark + funding + OI).
            r = await client.post(self.INFO_URL, json={"type": "metaAndAssetCtxs"})
            r.raise_for_status()
            payload = r.json()
            # Layout: [meta, [ctx_for_asset_0, ctx_for_asset_1, ...]]
            self._ctxes = payload[1] if len(payload) > 1 else []

    # ---- Public WebSocket ----

    async def _connect_ws(self) -> None:
        self._ws = await websockets.connect(self._ws_url, ping_interval=20, ping_timeout=20)
        # Subscribe to allMids: { "type": "allMids" }
        await self._ws.send(json.dumps({"type": "allMids"}))

    async def funding_stream(self) -> AsyncIterator[HyperliquidFundingSnapshot]:
        """
        Async generator that yields a HyperliquidFundingSnapshot each time
        allMids updates. Caller is responsible for breaking out of the loop.

        This is a READ-only stream -- it gives you mid prices but not funding
        directly. For funding, callers should combine with periodic REST polls
        (next_funding_at_ms changes infrequently; rate updates every hour).
        """
        if not self._connected:
            await self.start()

        assert self._ws is not None, "WS not connected after start()"
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                chan = msg.get("channel")
                if chan != "allMids":
                    continue
                data = msg.get("data", {})
                # data is { "BTC": "65000.5", "ETH": "3500.1", ... }
                now = time.time()
                self._all_mids = {k: Decimal(v) for k, v in data.items() if v is not None}
                snap = self._build_snapshot(now)
                yield snap
        except websockets.ConnectionClosed:
            log.warning("hl.ws.disconnected")
            self._connected = False
            raise

    # ---- Snapshot construction ----

    def _build_snapshot(self, taken_at: float) -> HyperliquidFundingSnapshot:
        """Combine last-known allMids + asset contexts into a single snapshot."""
        assets: dict[str, HyperliquidAsset] = {}
        for idx, symbol in enumerate(self._universe_symbols):
            if idx >= len(self._ctxes):
                continue
            ctx = self._ctxes[idx]
            mark_px_str = ctx.get("markPx")
            funding_str = ctx.get("funding")
            next_ms = ctx.get("nextFundingTime") or 0
            oi_str = ctx.get("openInterest")
            mark_px = self._all_mids.get(symbol) or (Decimal(mark_px_str) if mark_px_str else Decimal("0"))
            funding = Decimal(funding_str) if funding_str else Decimal("0")
            oi = Decimal(oi_str) if oi_str else Decimal("0")
            if mark_px <= 0:
                continue
            assets[symbol] = HyperliquidAsset(
                symbol=symbol,
                mark_price=mark_px,
                funding_rate=funding,
                next_funding_at_ms=int(next_ms),
                open_interest=oi,
            )
        return HyperliquidFundingSnapshot(taken_at=taken_at, assets=assets)


__all__ = [
    "HyperliquidConnector",
    "HyperliquidAsset",
    "HyperliquidFundingSnapshot",
]
