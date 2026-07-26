"""SettingsService -- typed access to ``app_settings`` with caching.

Public API:
    - ``bootstrap_defaults(session)`` -- seed the canonical keys the
      first time the app starts; idempotent (skip rows that exist).
    - ``set(session, key, value, value_type, category, ...)`` --
      validate the value against its declared type, write to DB via
      ``SettingsRepository``, invalidate the cache for the key.
    - ``get_int / get_float / get_bool / get_str / get_list / get_json``
      -- typed read of a single key (no cache).
    - ``get_int_cached / get_float_cached / get_bool_cached`` -- same as
      above but backed by a per-process LRU cache with TTL (5s default).
    - ``reload(session, key)`` -- drop the cache entry for ``key``.

Fase 8.7 -- settings-in-DB.  Reads from the scanner and executor should
use the ``_cached`` variants to avoid hitting Postgres every scan tick;
reads from the dashboard can use the plain variants.

The cache is per-``SettingsService`` instance, which is meant to be a
process-local singleton.  In tests we instantiate a fresh service per
test so cached state does not leak.
"""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AppSettingCategory,
    AppSettingValueType,
)
from app.services.settings_repository import SettingsRepository

# ---------------------------------------------------------------------------
# Canonical defaults seeded on first startup
# ---------------------------------------------------------------------------

# Each row is (key, default value, value_type, category, description,
# min_value).  ``min_value`` is a soft constraint enforced by ``set``
# for int/float (e.g. ``TRIANGULAR_FEE_BPS`` cannot be negative).
#
# The category / type drive the API filters; descriptions power the
# frontend tooltips.
DEFAULT_REGISTRY: list[dict[str, Any]] = [
    # ----- SYSTEM -----
    {"key": "DRY_RUN", "value": True,
     "value_type": AppSettingValueType.BOOL,
     "category": AppSettingCategory.SYSTEM,
     "description": "Paper-trade mode. Live trading requires Boris explicit confirmation.",
     "min_value": None},
    {"key": "LOG_LEVEL", "value": "INFO",
     "value_type": AppSettingValueType.STRING,
     "category": AppSettingCategory.SYSTEM,
     "description": "Application log level (DEBUG/INFO/WARNING/ERROR/CRITICAL).",
     "min_value": None},
    {"key": "ENABLED_EXCHANGES", "value": "binanceusdm,bybit",
     "value_type": AppSettingValueType.STRING,
     "category": AppSettingCategory.SYSTEM,
     "description": "Comma-separated ccxt ids.",
     "min_value": None},

    # ----- TRIANGULAR -----
    {"key": "TRIANGULAR_FEE_BPS", "value": 10,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.TRIANGULAR,
     "description": "Fee per leg in basis points (Binance USD-M retail).",
     "min_value": 0},
    {"key": "TRIANGULAR_MIN_EDGE_BPS", "value": 30.0,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.TRIANGULAR,
     "description": "Reject cycles with net edge below this many bps.",
     "min_value": 0.0},
    {"key": "TRIANGULAR_INTERVAL_SECONDS", "value": 30,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.TRIANGULAR,
     "description": "How often the tri_scanner loop iterates (seconds).",
     "min_value": 1},
    {"key": "TRIANGULAR_AUTO_EXECUTE", "value": False,
     "value_type": AppSettingValueType.BOOL,
     "category": AppSettingCategory.TRIANGULAR,
     "description": "When true, the daemon auto-executes cycles that pass the risk gate.",
     "min_value": None},
    {"key": "TRIANGULAR_SYMBOLS_PER_VENUE",
     "value": {"binanceusdm": ["BTC/USDT", "ETH/USDT", "ETH/BTC"]},
     "value_type": AppSettingValueType.JSON,
     "category": AppSettingCategory.TRIANGULAR,
     "description": "Per-venue list of symbols to scan for triangles.",
     "min_value": None},

    # ----- RISK -----
    {"key": "MAX_DRAWDOWN_PCT", "value": 15.0,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.RISK,
     "description": "Halt all trading if drawdown from peak exceeds this %.",
     "min_value": 0.0},
    {"key": "MAX_DAILY_LOSS_PCT", "value": 2.0,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.RISK,
     "description": "Halt at -2% daily PnL.",
     "min_value": 0.0},
    {"key": "MAX_CONSECUTIVE_LOSSES", "value": 2,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.RISK,
     "description": "Halt after N consecutive losing trades.",
     "min_value": 1},
    {"key": "RISK_PER_TRADE_PCT", "value": 1.0,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.RISK,
     "description": "Position size as % of equity per trade.",
     "min_value": 0.0},
    {"key": "MAX_TRADES_PER_DAY", "value": 4,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.RISK,
     "description": "Hard cap on entries per calendar day.",
     "min_value": 1},
    {"key": "MAX_ENTRIES_PER_FUNDING", "value": 2,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.RISK,
     "description": "Max 2 entries per funding interval.",
     "min_value": 1},

    # ----- MONITOR (Fase 8.8 settings hot-reload) -----
    # Hot-reloadable knobs for the position_monitor loops. Edited at runtime
    # via the dashboard or the /settings endpoint; cached in process for 5s
    # to avoid hammering the DB every 30s tick.
    {"key": "MONITOR_MAX_HOLD_HOURS", "value": 168.0,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.MONITOR,
     "description": "Safety net: close any position held longer than this.",
     "min_value": 0.5},
    {"key": "MONITOR_SPREAD_NORMALISED_RATIO", "value": 0.5,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.MONITOR,
     "description": "Close when live basis / entry_spread falls below this ratio.",
     "min_value": 0.0},
    {"key": "MONITOR_ATR_SL_MULT", "value": 0.8,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.MONITOR,
     "description": "STOP_LOSS threshold multiplier on ATR(15m) * qty.",
     "min_value": 0.0},
    {"key": "MONITOR_ATR_TP_MULT", "value": 0.4,
     "value_type": AppSettingValueType.FLOAT,
     "category": AppSettingCategory.MONITOR,
     "description": "TAKE_PROFIT threshold multiplier on ATR(15m) * qty.",
     "min_value": 0.0},
    {"key": "MONITOR_PERSIST_TICKS", "value": 2,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.MONITOR,
     "description": "Persist funding_collected / unrealized_pnl to the DB every N ticks (1 = every tick).",
     "min_value": 1},
    {"key": "RECONCILER_ENABLED", "value": True,
     "value_type": AppSettingValueType.BOOL,
     "category": AppSettingCategory.MONITOR,
     "description": "Poll exchanges to reconcile PENDING orders against real fills.",
     "min_value": None},
    {"key": "RECONCILER_INTERVAL_SECONDS", "value": 30,
     "value_type": AppSettingValueType.INT,
     "category": AppSettingCategory.MONITOR,
     "description": "Seconds between exchange reconciler ticks.",
     "min_value": 5},
]


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _validate_value(
    value: Any,
    value_type: AppSettingValueType,
    min_value: float | int | None,
) -> Any:
    """Coerce + validate ``value`` against the declared ``value_type``.

    Returns the canonicalised value (e.g. an int stored as ``10.0``
    becomes ``10``).  Raises ``ValueError`` with a precise message on
    mismatch.
    """
    if value_type == AppSettingValueType.INT:
        if isinstance(value, bool):
            raise ValueError("INT value cannot be a bool (use the BOOL type)")
        if isinstance(value, int):
            coerced = value
        elif isinstance(value, float):
            if not value.is_integer():
                raise ValueError(
                    f"INT value cannot be a non-integer float: {value!r}"
                )
            coerced = int(value)
        else:
            raise ValueError(
                f"value_type mismatch: expected int, got {type(value).__name__}"
            )
        if min_value is not None and coerced < min_value:
            raise ValueError(
                f"value must be >= {min_value}; got {coerced!r}"
            )
        return coerced

    if value_type == AppSettingValueType.FLOAT:
        if isinstance(value, bool):
            raise ValueError("FLOAT value cannot be a bool (use the BOOL type)")
        if isinstance(value, int | float):
            coerced = float(value)
        elif isinstance(value, Decimal):
            coerced = float(value)
        else:
            raise ValueError(f"value_type mismatch: expected float, got {type(value).__name__}")
        if min_value is not None and coerced < min_value:
            raise ValueError(
                f"value must be >= {min_value}; got {coerced!r}"
            )
        return coerced

    if value_type == AppSettingValueType.BOOL:
        if not isinstance(value, bool):
            raise ValueError(f"value_type mismatch: expected bool, got {type(value).__name__}")
        return value

    if value_type == AppSettingValueType.STRING:
        if not isinstance(value, str):
            raise ValueError(f"value_type mismatch: expected str, got {type(value).__name__}")
        return value

    if value_type == AppSettingValueType.LIST:
        if not isinstance(value, list):
            raise ValueError(f"value_type mismatch: expected list, got {type(value).__name__}")
        return value

    if value_type == AppSettingValueType.JSON:
        # JSON is opaque; only reject obviously-bad scalars.
        if value is None or isinstance(value, str | int | float | bool):
            raise ValueError(
                "JSON value must be an object or array; got scalar"
            )
        return value

    raise ValueError(f"unsupported value_type: {value_type!r}")


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

@dataclass
class _CacheEntry:
    value: Any
    expires_at: float  # monotonic seconds


class _TtlCache:
    """Tiny TTL cache (LRU on overflow) for SettingsService."""

    def __init__(self, ttl_seconds: float = 5.0, capacity: int = 256):
        self._ttl = ttl_seconds
        self._capacity = capacity
        self._data: OrderedDict[str, _CacheEntry] = OrderedDict()

    def get(self, key: str) -> Any | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        if entry.expires_at <= time.monotonic():
            self._data.pop(key, None)
            return None
        # LRU bump
        self._data.move_to_end(key)
        return entry.value

    def set(self, key: str, value: Any) -> None:
        if key in self._data:
            self._data.move_to_end(key)
        self._data[key] = _CacheEntry(
            value=value, expires_at=time.monotonic() + self._ttl,
        )
        while len(self._data) > self._capacity:
            self._data.popitem(last=False)

    def invalidate(self, key: str) -> None:
        self._data.pop(key, None)

    def clear(self) -> None:
        self._data.clear()


# ---------------------------------------------------------------------------
# SettingsService
# ---------------------------------------------------------------------------

class SettingsService:
    """Typed access to runtime-configurable knobs."""

    def __init__(self, ttl_seconds: float = 5.0, capacity: int = 256):
        self._repo = SettingsRepository()
        self._cache = _TtlCache(ttl_seconds=ttl_seconds, capacity=capacity)
        self._default_by_key: dict[str, dict[str, Any]] = {
            row["key"]: row for row in DEFAULT_REGISTRY
        }

    # ------------------------------------------------------------------
    # Bootstrap
    # ------------------------------------------------------------------

    async def bootstrap_defaults(
        self, session: AsyncSession, actor: str = "system",
    ) -> int:
        """Insert any missing canonical defaults.  Returns the count inserted.

        Idempotent: existing rows are skipped.  Safe to call from the
        app lifespan at startup.
        """
        inserted = 0
        for row in DEFAULT_REGISTRY:
            existing = await self._repo.get(session, row["key"])
            if existing is not None:
                continue
            await self._repo.upsert(
                session,
                key=row["key"],
                value=row["value"],
                value_type=row["value_type"],
                category=row["category"],
                description=row["description"],
                actor=actor,
                reason="bootstrap default",
            )
            inserted += 1
        await session.flush()
        return inserted

    # ------------------------------------------------------------------
    # Write path
    # ------------------------------------------------------------------

    async def set(
        self,
        session: AsyncSession,
        key: str,
        value: Any,
        value_type: AppSettingValueType,
        category: AppSettingCategory,
        description: str | None = None,
        actor: str = "system",
        reason: str | None = None,
    ) -> None:
        """Validate, persist, and invalidate the cache for ``key``."""
        # Pull default constraints if we know about the key.
        default_row = self._default_by_key.get(key)
        min_value = default_row["min_value"] if default_row else None

        coerced = _validate_value(value, value_type, min_value)

        await self._repo.upsert(
            session,
            key=key,
            value=coerced,
            value_type=value_type,
            category=category,
            description=description
            if description is not None
            else (default_row["description"] if default_row else None),
            actor=actor,
            reason=reason,
        )
        # Cache invalidation happens at the boundary, not in the repo,
        # because callers may use ``set`` without ever calling the
        # cached getter (e.g. CLI tooling).
        self._cache.invalidate(key)

    # ------------------------------------------------------------------
    # Read path (uncached) -- one DB hit, returns typed value or default
    # ------------------------------------------------------------------

    async def _get_raw(
        self,
        session: AsyncSession,
        key: str,
        default: Any,
    ) -> Any:
        """Return the raw ``value_json`` for ``key`` (no caching)."""
        row = await self._repo.get(session, key)
        if row is None:
            return default
        return row.value_json

    async def get_int(
        self, session: AsyncSession, key: str, default: int = 0,
    ) -> int:
        v = await self._get_raw(session, key, default)
        if v is None:
            return default
        return int(v)

    async def get_float(
        self, session: AsyncSession, key: str, default: float = 0.0,
    ) -> float:
        v = await self._get_raw(session, key, default)
        if v is None:
            return default
        return float(v)

    async def get_bool(
        self, session: AsyncSession, key: str, default: bool = False,
    ) -> bool:
        v = await self._get_raw(session, key, default)
        if v is None:
            return default
        return bool(v)

    async def get_str(
        self, session: AsyncSession, key: str, default: str = "",
    ) -> str:
        v = await self._get_raw(session, key, default)
        if v is None:
            return default
        return str(v)

    async def get_list(
        self, session: AsyncSession, key: str, default: list | None = None,
    ) -> list:
        v = await self._get_raw(session, key, default)
        if v is None:
            return list(default) if default else []
        if not isinstance(v, list):
            raise ValueError(
                f"{key!r} is not a list in DB (got {type(v).__name__})"
            )
        return list(v)

    async def get_json(
        self, session: AsyncSession, key: str, default: Any = None,
    ) -> Any:
        v = await self._get_raw(session, key, default)
        return v

    # ------------------------------------------------------------------
    # Cached read path -- bounded TTL cache
    # ------------------------------------------------------------------

    async def _get_cached_raw(
        self, session: AsyncSession, key: str, default: Any,
    ) -> Any:
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        v = await self._get_raw(session, key, default)
        if v is not None:
            self._cache.set(key, v)
        return v

    async def get_int_cached(
        self, session: AsyncSession, key: str, default: int = 0,
    ) -> int:
        return int(await self._get_cached_raw(session, key, default))

    async def get_float_cached(
        self, session: AsyncSession, key: str, default: float = 0.0,
    ) -> float:
        return float(await self._get_cached_raw(session, key, default))

    async def get_bool_cached(
        self, session: AsyncSession, key: str, default: bool = False,
    ) -> bool:
        return bool(await self._get_cached_raw(session, key, default))

    async def get_str_cached(
        self, session: AsyncSession, key: str, default: str = "",
    ) -> str:
        return str(await self._get_cached_raw(session, key, default))

    async def get_list_cached(
        self, session: AsyncSession, key: str, default: list | None = None,
    ) -> list:
        return list(await self._get_cached_raw(session, key, default or []))

    async def get_json_cached(
        self, session: AsyncSession, key: str, default: Any = None,
    ) -> Any:
        return await self._get_cached_raw(session, key, default)

    # ------------------------------------------------------------------
    # Cache control
    # ------------------------------------------------------------------

    async def reload(
        self, session: AsyncSession, key: str,
    ) -> Any:
        """Drop the cache entry for ``key`` and re-read from DB."""
        self._cache.invalidate(key)
        return await self._get_raw(session, key, None)

    def reload_all(self) -> None:
        """Drop every cached entry. Cheap; useful after a bulk edit."""
        self._cache.clear()
