"""
Structured JSON logger (BrokeBot style) + plain console for dev.

Reference: BrokeBot (GareBear99/BrokeBot) src/logger.py.

Output format (production): one JSON object per line. Easy to ingest into
ELK / Loki / CloudWatch without a parser.

Output format (dev): human-readable console, color-coded by level.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from app.core.config import settings


def configure_logging() -> None:
    """Idempotent. Call once at startup."""
    log_level = getattr(logging, settings.LOG_LEVEL)

    # Configure stdlib root logger so libraries (uvicorn, sqlalchemy) also obey.
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
    )

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
    ]

    if settings.is_production:
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    structlog.configure(
        processors=shared_processors + [renderer],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Convenience accessor. Use as: `log = get_logger(__name__)`."""
    return structlog.get_logger(name)


__all__ = ["configure_logging", "get_logger"]
