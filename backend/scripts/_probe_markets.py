"""One-shot probe to see which trading pairs exist on which ccxt.pro venue.

Usage (from /home/borisduin/.../arbitraje/funding-arbitrage):

    docker compose -f docker-compose.dev.yml run --rm backend \
        python -m scripts._probe_markets
"""
import asyncio

import ccxt.pro as ccxt_pro


SYMBOLS_TO_PROBE = [
    "BTC/USDT",
    "ETH/USDT",
    "ETH/BTC",
    "SOL/USDT",
    "SOL/BTC",
    "SOL/ETH",
    "BNB/USDT",
    "BNB/BTC",
    "BNB/ETH",
    "XRP/USDT",
    "DOGE/USDT",
    "LINK/USDT",
    "AVAX/USDT",
    "MATIC/USDT",
    "BNB/ETH",
    "BNB/USDT:USDT",
]


async def main() -> None:
    for venue_id in ["binanceusdm", "bybit", "okx", "binance"]:
        cls = getattr(ccxt_pro, venue_id, None)
        if cls is None:
            print(f"{venue_id}: NOT SUPPORTED in ccxt.pro")
            continue
        client = cls({"enableRateLimit": True})
        try:
            await client.load_markets()
            ms = client.markets
            print(f"\n=== {venue_id} ({len(ms)} markets total) ===")
            for sym in SYMBOLS_TO_PROBE:
                print(f"  {venue_id} {sym}: {'YES' if sym in ms else '--'}")
        finally:
            await client.close()


if __name__ == "__main__":
    asyncio.run(main())
