"""Smoke test for the live Binance connector (Fase 9.6).

Goal: prove the wiring works end-to-end against the real Binance mainnet
WITHOUT sending any orders. The script:

  1. Loads the Fernet-encrypted API key from the vault
     (or env vars, if FERNET_MASTER_KEY and BINANCE_API_KEY/SECRET are set).
  2. Constructs a ``binanceusdm`` ccxt client.
  3. Calls ``fetch_balance`` to verify the keys are accepted by Binance.
  4. Calls ``fetch_ticker`` on a few USD-M perp symbols to verify the
     read-only data path.
  5. Constructs a ``BinanceTriangularConnector`` and verifies the venue
     whitelist rejects anything non-Binance.
  6. Does NOT call ``create_order`` (no live orders).

The test exits 0 on success, 1 on any failure. The companion CI script
``scripts/smoke_binance_mainnet.sh`` runs this inside the backend
container so the same image that ships to prod is the one we validate.

Usage:
    docker compose run --rm backend python -m scripts.smoke_binance_mainnet

Or with explicit credentials (preferred for CI; vault in production):
    BINANCE_API_KEY=xxx BINANCE_API_SECRET=yyy \
    docker compose run --rm backend python -m scripts.smoke_binance_mainnet
"""

from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal

import structlog

log = structlog.get_logger(__name__)

# Symbols to ping in the read-only ticker check. If all of these resolve
# we have working read access to Binance USD-M perps.
SMOKE_SYMBOLS: tuple[str, ...] = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")


async def main() -> int:
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")

    if not api_key or not api_secret:
        log.warning(
            "smoke.binance.no_credentials",
            hint="set BINANCE_API_KEY + BINANCE_API_SECRET (or load from vault). "
                 "Skipping live connectivity check; only validating imports.",
        )
        # Without creds we can still verify the import surface and the
        # venue whitelist (defense in depth).
        from app.services.tri_live_connector import (
            BinanceTriangularConnector,
            SUPPORTED_VENUES,
        )

        assert "binanceusdm" in SUPPORTED_VENUES, "binanceusdm must be in venue whitelist"
        log.info("smoke.binance.whitelist_ok", supported=sorted(SUPPORTED_VENUES))
        return 0

    import ccxt

    log.info("smoke.binance.constructing_client")
    exchange = ccxt.binanceusdm({
        "apiKey": api_key,
        "secret": api_secret,
        "enableRateLimit": True,
        "options": {"defaultType": "swap"},
    })

    try:
        # 1) auth check via balance
        log.info("smoke.binance.fetching_balance")
        balance = await asyncio.to_thread(exchange.fetch_balance)
        usdt = balance.get("USDT", {}) or balance.get("total", {}).get("USDT", 0)
        log.info("smoke.binance.balance_ok", usdt_free=usdt)

        # 2) ticker read
        for symbol in SMOKE_SYMBOLS:
            log.info("smoke.binance.fetching_ticker", symbol=symbol)
            t = await asyncio.to_thread(exchange.fetch_ticker, symbol)
            assert t.get("last") is not None, f"no last price for {symbol}"
            log.info("smoke.binance.ticker_ok", symbol=symbol, last=t["last"])

        # 3) connector construction
        from app.services.tri_live_connector import (
            BinanceTriangularConnector,
            SUPPORTED_VENUES,
        )

        connector = BinanceTriangularConnector(exchange=exchange)
        assert "binanceusdm" in SUPPORTED_VENUES
        log.info("smoke.binance.connector_ok", supported=sorted(SUPPORTED_VENUES))

        # 4) venue whitelist defense: a fake LegOutcome call on a non-Binance
        # venue must return filled=False (no order sent).
        from app.models import OrderSide
        from app.services.tri_executor import LegOutcome

        outcome = await connector.place_leg(
            venue="bybit",  # not whitelisted
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.001"),
            price=Decimal("0"),
            leg_timeout_ms=100,
        )
        assert outcome.filled is False, "non-Binance venue must not place orders"
        log.info("smoke.binance.whitelist_rejects_non_binance", error=outcome.error)
        return 0
    except Exception as exc:
        log.error("smoke.binance.failed", error=str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
