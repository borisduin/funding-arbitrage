"""Config validation tests."""

from __future__ import annotations

from app.core.config import get_settings


def test_default_dry_run_is_true() -> None:
    """DRY_RUN default must be true for safety."""
    get_settings.cache_clear()
    s = get_settings()
    assert s.DRY_RUN is True


def test_default_exchanges_list() -> None:
    get_settings.cache_clear()
    s = get_settings()
    assert "binanceusdm" in s.exchange_list
    assert "hyperliquid" in s.exchange_list


def test_log_level_normalized_upper() -> None:
    """log_level should be normalized to uppercase."""
    import os
    os.environ["LOG_LEVEL"] = "debug"
    get_settings.cache_clear()
    try:
        s = get_settings()
        assert s.LOG_LEVEL == "DEBUG"
    finally:
        del os.environ["LOG_LEVEL"]
        get_settings.cache_clear()
