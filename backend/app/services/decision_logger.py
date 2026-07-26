"""JSONL decision logger (BrokeBot port).

Append-only structured log for every entry/exit/decision/error/info event the
strategy emits. Each call writes exactly one JSON object on its own line, with
an ISO-8601 ``ts`` timestamp and a ``type`` discriminator for easy filtering.

Thread-safe: a single :class:`threading.Lock` serialises writes so concurrent
loggers cannot interleave bytes mid-line. The file is re-resolved per write
to honour a daily-rotation policy without forcing a singleton lifetime.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any


class JsonlLogger:
    """Append-only JSONL logger with a per-day rotated file.

    The default directory (``logs/arbitraje``) lives at the repo root so the
    mounted Docker volume can persist it. Tests pass a ``tmp_path`` to keep
    runs hermetic.
    """

    def __init__(self, log_dir: str | Path = "logs/arbitraje") -> None:
        self._log_dir = Path(log_dir)
        self._lock = threading.Lock()

    def _current_file(self) -> Path:
        self._log_dir.mkdir(parents=True, exist_ok=True)
        date_str = datetime.now().strftime("%Y-%m-%d")
        return self._log_dir / f"decisions_{date_str}.jsonl"

    def _write(self, payload: Mapping[str, Any]) -> None:
        with self._lock:
            target = self._current_file()
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, default=str, ensure_ascii=False))
                fh.write("\n")

    def log_decision(
        self,
        *,
        symbol: str,
        state: str,
        funding_rate: float,
        mins_to_funding: float,
        spread: float,
        atr_15m: float,
        decision: str,
        reason: list[str],
        **extra: Any,
    ) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now().isoformat(),
            "type": "decision",
            "symbol": symbol,
            "state": state,
            "funding_rate": funding_rate,
            "mins_to_funding": mins_to_funding,
            "spread": spread,
            "atr_15m": atr_15m,
            "decision": decision,
            "reason": list(reason),
        }
        payload.update(extra)
        self._write(payload)

    def log_entry(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        entry_price: float,
        funding_rate: float,
        order_id: str | None = None,
        **extra: Any,
    ) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now().isoformat(),
            "type": "entry",
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "entry_price": entry_price,
            "funding_rate": funding_rate,
            "order_id": order_id,
        }
        payload.update(extra)
        self._write(payload)

    def log_exit(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        exit_price: float,
        pnl: float,
        reason: str,
        order_id: str | None = None,
        **extra: Any,
    ) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now().isoformat(),
            "type": "exit",
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "exit_price": exit_price,
            "pnl": pnl,
            "reason": reason,
            "order_id": order_id,
        }
        payload.update(extra)
        self._write(payload)

    def log_info(self, message: str, **extra: Any) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now().isoformat(),
            "type": "info",
            "message": message,
        }
        payload.update(extra)
        self._write(payload)

    def log_error(self, error_type: str, message: str, **extra: Any) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now().isoformat(),
            "type": "error",
            "error_type": error_type,
            "message": message,
        }
        payload.update(extra)
        self._write(payload)


__all__ = ["JsonlLogger"]
