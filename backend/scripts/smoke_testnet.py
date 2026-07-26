"""Smoke test for the live testnet connectivity (P-12, Fase 9.x).

Goal: prove the live executor wiring works against Binance testnet
and Bybit testnet WITHOUT sending any orders. The script:

  1. Reads ``BINANCEUSDM_API_KEY``/``BINANCEUSDM_SECRET`` (or
     ``BINANCE_API_KEY``/``BINANCE_SECRET`` as a fallback) and
     ``BYBIT_API_KEY``/``BYBIT_SECRET`` from env.
  2. Constructs a ``binanceusdm`` ccxt client with ``set_sandbox_mode(True)``
     (testnet by default; mainnet only when ``LIVE_TRADING=mainnet``).
  3. Calls ``fetch_balance`` to verify the keys are accepted.
  4. Calls ``fetch_ticker`` on a few USD-M perp symbols to verify the
     read-only data path.
  5. Repeats 2-4 for Bybit (``bybit`` ccxt id).
  6. Does NOT call ``create_order`` (no live orders).

The test exits 0 on success for both venues, 1 on any failure.

Usage (from the backend container):
    docker compose -f docker-compose.yml run --rm backend python -m scripts.smoke_testnet

The keys are read from the container env (loaded from
``backend/.env`` by docker compose).
"""

from __future__ import annotations

import asyncio
import os
import sys

import structlog

log = structlog.get_logger(__name__)

# Symbols to ping in the read-only ticker check. If all of these resolve
# we have working read access to the venue's USD-M perps.
SMOKE_SYMBOLS: tuple[str, ...] = (
    "BTC/USDT:USDT",
    "ETH/USDT:USDT",
    "SOL/USDT:USDT",
)


def _read_env_creds(prefixes: tuple[str, ...]) -> tuple[str, str] | None:
    """Read ``{prefix}_API_KEY`` and ``{prefix}_SECRET`` from env.

    Tries each prefix in order; returns the first match. Returns
    None when no prefix yields both an API key and a secret.
    """
    for prefix in prefixes:
        api_key = os.environ.get(f"{prefix}_API_KEY", "").strip()
        secret = os.environ.get(f"{prefix}_SECRET", "").strip()
        if api_key and secret:
            return api_key, secret
    return None


async def _check_venue(
    ccxt_id: str,
    prefixes: tuple[str, ...],
    label: str,
    *,
    sandbox: bool,
) -> tuple[bool, str]:
    """Verify connectivity + read access for one venue.

    Returns ``(success, error_message)``. The error message is empty
    on success and a short reason on failure.
    """
    creds = _read_env_creds(prefixes)
    if creds is None:
        joined = " or ".join(f"{p}_API_KEY" for p in prefixes)
        msg = (
            f"missing {joined} env vars; set both in backend/.env and re-run"
        )
        log.warning("smoke.testnet.no_credentials", venue=label, prefixes=prefixes)
        return False, msg

    api_key, secret = creds
    import ccxt

    log.info("smoke.testnet.constructing_client", venue=label, sandbox=sandbox)
    klass = getattr(ccxt, ccxt_id)
    client = klass({
        "apiKey": api_key,
        "secret": secret,
        "enableRateLimit": True,
        "options": {"defaultType": "swap"},
    })
    if sandbox:
        client.set_sandbox_mode(True)

    try:
        # 1) auth check via balance
        log.info("smoke.testnet.fetching_balance", venue=label)
        balance = await asyncio.to_thread(client.fetch_balance)
        usdt = balance.get("USDT", {}) or balance.get("total", {}).get("USDT", 0)
        log.info("smoke.testnet.balance_ok", venue=label, usdt_free=usdt)

        # 2) ticker read
        for symbol in SMOKE_SYMBOLS:
            log.info("smoke.testnet.fetching_ticker", venue=label, symbol=symbol)
            t = await asyncio.to_thread(client.fetch_ticker, symbol)
            last = t.get("last")
            if last is None:
                return False, f"no last price for {symbol} on {label}"
            log.info(
                "smoke.testnet.ticker_ok", venue=label, symbol=symbol, last=last,
            )
        return True, ""
    except Exception as exc:
        log.error("smoke.testnet.failed", venue=label, error=str(exc))
        return False, str(exc)


async def main() -> int:
    sandbox = os.environ.get("LIVE_TRADING", "testnet") != "mainnet"
    log.info("smoke.testnet.start", sandbox=sandbox)

    binance_ok, binance_err = await _check_venue(
        ccxt_id="binanceusdm",
        prefixes=("BINANCEUSDM", "BINANCE"),
        label="binance_testnet",
        sandbox=sandbox,
    )
    bybit_ok, bybit_err = await _check_venue(
        ccxt_id="bybit",
        prefixes=("BYBIT",),
        label="bybit_testnet",
        sandbox=sandbox,
    )

    if binance_ok and bybit_ok:
        log.info("smoke.testnet.all_ok", sandbox=sandbox)
        return 0

    if not binance_ok:
        log.warning("smoke.testnet.binance_failed", error=binance_err)
    if not bybit_ok:
        log.warning("smoke.testnet.bybit_failed", error=bybit_err)
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
