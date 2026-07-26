"""Helper to PUT the TRIANGULAR_SYMBOLS_PER_VENUE update via curl.

Usage:
    python3 scripts/settings_tier1_update.py

Hardcodes the new tier-1 universe (BTC + ETH + SOL + BNB on
binanceusdm). Idempotent -- running twice keeps the latest value.
"""
import json
import urllib.request

PAYLOAD = {
    "value": {
        "binanceusdm": [
            "BTC/USDT", "ETH/USDT", "ETH/BTC",
            "SOL/USDT", "SOL/ETH", "SOL/BTC",
            "BNB/USDT", "BNB/ETH", "BNB/BTC",
        ],
    },
    "value_type": "json",
    "category": "triangular",
    "actor": "boris",
    "reason": "add SOL+BNB tier 1 per Boris recommendation ask",
}

req = urllib.request.Request(
    "http://localhost:8000/settings/TRIANGULAR_SYMBOLS_PER_VENUE",
    data=json.dumps(PAYLOAD).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="PUT",
)
with urllib.request.urlopen(req, timeout=10) as resp:
    print("PUT", resp.status, resp.read().decode())

req2 = urllib.request.Request(
    "http://localhost:8000/settings/TRIANGULAR_SYMBOLS_PER_VENUE/reload",
    method="POST",
)
with urllib.request.urlopen(req2, timeout=10) as resp:
    print("RELOAD", resp.status, resp.read().decode()[:200])
