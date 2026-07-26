"""Tests for the JSONL decision logger (BrokeBot port)."""

from __future__ import annotations

import json
from datetime import datetime

from app.services.decision_logger import JsonlLogger


def test_logger_creates_log_dir_and_dated_file(tmp_path) -> None:
    log = JsonlLogger(log_dir=tmp_path)
    log.log_decision(
        symbol="BTC/USDT:USDT",
        state="flat",
        funding_rate=0.001,
        mins_to_funding=30.0,
        spread=0.0001,
        atr_15m=12.0,
        decision="enter_SHORT",
        reason=["funding_extreme", "trend_filter_passed"],
    )
    expected = tmp_path / f"decisions_{datetime.now().strftime('%Y-%m-%d')}.jsonl"
    assert expected.exists()


def test_logger_appends_valid_json_per_line(tmp_path) -> None:
    log = JsonlLogger(log_dir=tmp_path)
    log.log_info("hello", k=1)
    log.log_error("boom", message="db down")
    log.log_entry(symbol="BTC/USDT:USDT", side="SHORT", quantity=0.01, entry_price=60000.0, funding_rate=0.001)
    log.log_exit(symbol="BTC/USDT:USDT", side="SHORT", quantity=0.01, exit_price=60100.0, pnl=1.0, reason="tp_hit")
    log.log_decision(
        symbol="BTC/USDT:USDT",
        state="flat",
        funding_rate=0.001,
        mins_to_funding=30.0,
        spread=0.0001,
        atr_15m=12.0,
        decision="enter_SHORT",
        reason=["funding_extreme"],
    )

    log_file = next(tmp_path.glob("decisions_*.jsonl"))
    lines = [json.loads(line) for line in log_file.read_text().splitlines() if line.strip()]
    assert len(lines) == 5

    types = [entry["type"] for entry in lines]
    assert types == ["info", "error", "entry", "exit", "decision"]

    # Every line carries an ISO timestamp.
    for entry in lines:
        datetime.fromisoformat(entry["ts"])

    # Decision payload preserves the structured reasons list verbatim.
    decision = lines[-1]
    assert decision["reason"] == ["funding_extreme"]
    assert decision["decision"] == "enter_SHORT"
    assert decision["symbol"] == "BTC/USDT:USDT"


def test_logger_is_thread_safe(tmp_path) -> None:
    """Concurrent loggers do not interleave bytes mid-line."""
    import threading

    log = JsonlLogger(log_dir=tmp_path)
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            for j in range(50):
                log.log_info("msg", worker=idx, j=j)
        except Exception as exc:  # pragma: no cover - surfaced via errors
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    log_file = next(tmp_path.glob("decisions_*.jsonl"))
    lines = [line for line in log_file.read_text().splitlines() if line.strip()]
    assert len(lines) == 8 * 50
    for line in lines:
        json.loads(line)  # every line must be valid JSON
