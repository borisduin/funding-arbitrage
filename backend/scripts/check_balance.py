"""Quick balance check for Binance USDT-M futures mainnet.

Reports the full balance (all currencies) so the operator can see
where their funds are.

Usage:
    docker compose -f docker-compose.yml run --rm \
      -e LIVE_TRADING=mainnet \
      backend python -m scripts.check_balance
"""

from __future__ import annotations

import asyncio
import os

import ccxt
import structlog

log = structlog.get_logger(__name__)


async def main() -> int:
    api_key = os.environ.get("BINANCEUSDM_API_KEY", "").strip()
    secret = os.environ.get("BINANCEUSDM_SECRET", "").strip()
    if not api_key or not secret:
        log.error("balance.no_credentials", hint="BINANCEUSDM_API_KEY / SECRET env vars missing")
        return 1

    client = ccxt.binanceusdm({
        "apiKey": api_key,
        "secret": secret,
        "enableRateLimit": True,
        "options": {"defaultType": "swap"},
    })
    # NO sandbox mode — this is mainnet.

    balance = await asyncio.to_thread(client.fetch_balance)
    print("=== Binance USDT-M Futures mainnet ===")
    print(f"  free:  {balance.get('USDT', {}).get('free')}")
    print(f"  used:  {balance.get('USDT', {}).get('used')}")
    print(f"  total: {balance.get('USDT', {}).get('total')}")
    print()
    print("=== All non-zero currencies ===")
    found = False
    for cur, info in balance.items():
        if cur in ("info", "timestamp", "datetime", "free", "used", "total"):
            continue
        if isinstance(info, dict):
            free = info.get("free", 0)
            used = info.get("used", 0)
            total = info.get("total", 0)
            if total and float(total) > 0:
                print(f"  {cur}: free={free} used={used} total={total}")
                found = True
    if not found:
        print("  (no non-zero currencies)")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(asyncio.run(main()))
