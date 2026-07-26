"""Tests for scripts.smoke_binance_mainnet (Fase 9.6 smoke).

The smoke is the live connectivity check before enabling DRY_RUN=false.
It must:
  - Exit 0 with no credentials (import surface + whitelist only).
  - Reject non-Binance venues at the connector level (defense in depth).
  - Exit 1 if the live balance/ticker fetch fails.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest


def test_main_no_credentials_exits_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without API keys we skip live calls but still validate imports + whitelist."""
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_API_SECRET", raising=False)

    from scripts import smoke_binance_mainnet

    rc = asyncio.run(smoke_binance_mainnet.main())
    assert rc == 0


def test_main_with_creds_calls_balance_then_tickers(monkeypatch: pytest.MonkeyPatch) -> None:
    """With API keys we must hit fetch_balance + fetch_ticker for each symbol."""
    monkeypatch.setenv("BINANCE_API_KEY", "fake-key")
    monkeypatch.setenv("BINANCE_API_SECRET", "fake-secret")

    from scripts import smoke_binance_mainnet

    fake_balance = {"USDT": {"free": 100.0, "used": 0.0, "total": 100.0}}
    fake_ticker = {"last": 50000.0, "bid": 49999.0, "ask": 50001.0}

    fake_exchange = MagicMock()
    fake_exchange.fetch_balance = MagicMock(return_value=fake_balance)
    fake_exchange.fetch_ticker = MagicMock(return_value=fake_ticker)

    with patch("ccxt.binanceusdm", return_value=fake_exchange):
        rc = asyncio.run(smoke_binance_mainnet.main())

    assert rc == 0
    assert fake_exchange.fetch_balance.call_count == 1
    # 3 symbols ticked
    assert fake_exchange.fetch_ticker.call_count == len(smoke_binance_mainnet.SMOKE_SYMBOLS)


def test_main_returns_1_on_balance_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """If fetch_balance raises, main returns 1 (smoke failure)."""
    monkeypatch.setenv("BINANCE_API_KEY", "fake-key")
    monkeypatch.setenv("BINANCE_API_SECRET", "fake-secret")

    from scripts import smoke_binance_mainnet

    fake_exchange = MagicMock()
    fake_exchange.fetch_balance = MagicMock(side_effect=RuntimeError("auth failed"))

    with patch("ccxt.binanceusdm", return_value=fake_exchange):
        rc = asyncio.run(smoke_binance_mainnet.main())

    assert rc == 1


@pytest.mark.asyncio
async def test_connector_rejects_non_binance_venue() -> None:
    """Live connector must return filled=False for non-Binance venues,
    even if the executor accidentally calls place_leg with the wrong venue.
    This is the defense-in-depth check: the venue whitelist is the
    last line before a real order hits the exchange.
    """
    from app.models import OrderSide
    from app.services.tri_live_connector import SUPPORTED_VENUES, BinanceTriangularConnector

    # Whitelist must be exactly what the code advertises.
    assert SUPPORTED_VENUES == frozenset({"binanceusdm"})

    fake_exchange = MagicMock()
    fake_exchange.create_order = MagicMock()  # must NOT be called
    connector = BinanceTriangularConnector(exchange=fake_exchange)

    outcome = await connector.place_leg(
        venue="bybit",
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        quantity=Decimal("0.001"),
        price=Decimal("0"),
        leg_timeout_ms=100,
    )

    assert outcome.filled is False
    assert "bybit" in outcome.error
    assert fake_exchange.create_order.call_count == 0, "non-Binance venue must not call create_order"
