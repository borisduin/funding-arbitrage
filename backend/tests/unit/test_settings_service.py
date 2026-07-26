"""Tests for SettingsService -- typed get/set with cache + hot-reload.

The service is the public API for the rest of the app:

    async with db.session_factory() as session:
        fee_bps = await SettingsService().get_int(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )

Plus:
    - type coercion (``get_int``, ``get_float``, ``get_bool``, ``get_str``,
      ``get_list``, ``get_json``)
    - default fallback when a key is missing
    - in-memory cache (TTL 5s) for hot-reload use cases
    - bootstrap_defaults() seeding the canonical keys on first start
    - reload() forcing a cache miss

Fase 8.7 -- settings-in-DB.  These tests are RED until we implement
``app.services.settings_service``.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    AppSettingCategory,
    AppSettingValueType,
    Base,
)
from app.services.settings_service import SettingsService


@pytest_asyncio.fixture
async def svc_factory(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    class _Stub:
        def __init__(self, f):
            self._f = f

        @property
        def session_factory(self):
            return self._f

    import app.models as models_mod
    monkeypatch.setattr(models_mod, "_db", _Stub(factory))
    yield factory
    await engine.dispose()


# ---------------------------------------------------------------------------
# Defaults / seeding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bootstrap_defaults_seeds_canonical_keys(svc_factory) -> None:
    service = SettingsService()

    async with svc_factory() as session:
        await service.bootstrap_defaults(session)
        await session.commit()

    async with svc_factory() as session:
        fee_row = await service._repo.get(session, "TRIANGULAR_FEE_BPS")
        dry_row = await service._repo.get(session, "DRY_RUN")
        min_edge_row = await service._repo.get(
            session, "TRIANGULAR_MIN_EDGE_BPS"
        )

    assert fee_row is not None
    assert fee_row.category == AppSettingCategory.TRIANGULAR
    assert fee_row.value_type == AppSettingValueType.INT

    assert dry_row is not None
    assert dry_row.category == AppSettingCategory.SYSTEM
    assert dry_row.value_type == AppSettingValueType.BOOL

    assert min_edge_row is not None


@pytest.mark.asyncio
async def test_bootstrap_defaults_is_idempotent(svc_factory) -> None:
    service = SettingsService()

    async with svc_factory() as session:
        await service.bootstrap_defaults(session)
        await session.commit()
    async with svc_factory() as session:
        await service.bootstrap_defaults(session)
        await session.commit()

    async with svc_factory() as session:
        # version should still be 0 because bootstrap_defaults
        # only inserts missing rows; never overwrites.
        fee_row = await service._repo.get(session, "TRIANGULAR_FEE_BPS")
    assert fee_row is not None
    assert fee_row.version == 0


# ---------------------------------------------------------------------------
# Typed getters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_int_returns_value_from_db(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=15, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()
        v = await service.get_int(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    assert v == 15


@pytest.mark.asyncio
async def test_get_int_uses_default_when_missing(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        v = await service.get_int(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    assert v == 10


@pytest.mark.asyncio
async def test_get_float_handles_int_value(svc_factory) -> None:
    """Even if the row was written as an int, get_float must coerce to float.

    Type drift between writers (e.g. dashboard wrote ``10``, scanner
    wrote ``10.0``) would otherwise explode downstream with TypeError.
    """
    service = SettingsService()
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="MAX_DRAWDOWN_PCT",
            value=15, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.RISK,
        )
        await session.commit()
        v = await service.get_float(
            session, "MAX_DRAWDOWN_PCT", default=15.0,
        )
    assert v == 15.0
    assert isinstance(v, float)


@pytest.mark.asyncio
async def test_get_bool_coerces_truthy_string(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        # Note: stored as string "true" -- the dashboard might persist
        # booleans as JSON true/false; the typing service must coerce.
        await service._repo.upsert(
            session, key="DRY_RUN",
            value=True, value_type=AppSettingValueType.BOOL,
            category=AppSettingCategory.SYSTEM,
        )
        await session.commit()
        v = await service.get_bool(
            session, "DRY_RUN", default=False,
        )
    assert v is True


@pytest.mark.asyncio
async def test_get_list_parses_json(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="TRIANGULAR_SYMBOLS_PER_VENUE",
            value=["BTC/USDT", "ETH/BTC"],
            value_type=AppSettingValueType.LIST,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()
        v = await service.get_list(
            session, "TRIANGULAR_SYMBOLS_PER_VENUE", default=[],
        )
    assert v == ["BTC/USDT", "ETH/BTC"]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_validates_type_match(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        with pytest.raises(ValueError, match="value_type mismatch"):
            await service.set(
                session, key="TRIANGULAR_FEE_BPS",
                value="not-an-int",
                value_type=AppSettingValueType.INT,
                category=AppSettingCategory.TRIANGULAR,
            )


@pytest.mark.asyncio
async def test_set_int_strips_decimal(svc_factory) -> None:
    """``10.0`` is a valid int value (coerced via round) -- common when
    a dashboard numeric input fields writes floats for everything.
    """
    service = SettingsService()
    async with svc_factory() as session:
        await service.set(
            session, key="TRIANGULAR_FEE_BPS",
            value=10.0, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()
    async with svc_factory() as session:
        row = await service._repo.get(session, "TRIANGULAR_FEE_BPS")
    assert row.value_json == 10


@pytest.mark.asyncio
async def test_set_negative_int_rejected(svc_factory) -> None:
    """Validate domain ranges at the boundary so callers get a fast
    ``ValueError`` before the row is written.
    """
    service = SettingsService()
    async with svc_factory() as session:
        with pytest.raises(ValueError, match="must be >="):
            await service.set(
                session, key="TRIANGULAR_FEE_BPS",
                value=-1, value_type=AppSettingValueType.INT,
                category=AppSettingCategory.TRIANGULAR,
            )


# ---------------------------------------------------------------------------
# Cache + hot reload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_returns_db_value_on_first_read(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=12, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()

    async with svc_factory() as session:
        v = await service.get_int_cached(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    assert v == 12


@pytest.mark.asyncio
async def test_cache_reload_picks_up_db_change(svc_factory) -> None:
    service = SettingsService()
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=10, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()

    async with svc_factory() as session:
        v1 = await service.get_int_cached(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=20, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()
        # Without reload, the cache should still report 10
        v2_cached = await service.get_int_cached(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )

    assert v1 == 10
    assert v2_cached == 10  # served from cache

    async with svc_factory() as session:
        await service.reload(session, "TRIANGULAR_FEE_BPS")
        v3 = await service.get_int_cached(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    assert v3 == 20  # post-reload picks up DB change


@pytest.mark.asyncio
async def test_set_invalidates_cache_for_key(svc_factory) -> None:
    """``set(...)`` must invalidate the cache for the touched key so the
    next read sees the new value.
    """
    service = SettingsService()
    async with svc_factory() as session:
        await service._repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=10, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()

    async with svc_factory() as session:
        v1 = await service.get_int_cached(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    async with svc_factory() as session:
        await service.set(
            session, key="TRIANGULAR_FEE_BPS",
            value=33, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()
        v2 = await service.get_int_cached(
            session, "TRIANGULAR_FEE_BPS", default=10,
        )
    assert v1 == 10
    assert v2 == 33
