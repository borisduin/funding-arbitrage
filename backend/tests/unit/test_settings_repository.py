"""Tests for the SettingsRepository -- CRUD on app_settings rows.

The repository is a thin SQLAlchemy layer:

    - ``get(key)`` -> AppSetting row or None
    - ``list_all(category=None)`` -> iterable of rows
    - ``upsert(key, value, value_type, category, ...)`` -> writes a row,
      bumps ``version``, and creates an AppSettingHistory audit entry
    - ``delete(key)`` -> removes a row

Fase 8.7 -- settings-in-DB.  These tests are RED until we implement
``app.services.settings_repository``.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    AppSettingCategory,
    AppSettingHistory,
    AppSettingValueType,
    Base,
)


@pytest_asyncio.fixture
async def repo_factory():
    """Yield an in-memory DB factory + patch ``app.models.db`` so the
    repository can call ``db.session_factory()`` like the rest of the
    codebase.
    """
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

    # The repository talks to ``app.models.db.session_factory()``, so we
    # leave the test's own factory attached to ``app.models.db`` for the
    # duration of the test and let the repository module import it
    # naturally.  We don't need to patch anything here -- the import of
    # ``app.services.settings_repository`` happens fresh in each test.

    yield factory
    await engine.dispose()


async def _import_repo():
    """Import the repository module fresh (test isolation)."""
    from app.services.settings_repository import SettingsRepository
    return SettingsRepository()


# ---------------------------------------------------------------------------
# get / list_all
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_returns_none_when_missing(repo_factory) -> None:
    repo = await _import_repo()
    async with repo_factory() as session:
        row = await repo.get(session, "TRIANGULAR_FEE_BPS")
    assert row is None


@pytest.mark.asyncio
async def test_upsert_then_get_returns_the_row(repo_factory) -> None:
    repo = await _import_repo()
    async with repo_factory() as session:
        await repo.upsert(
            session,
            key="TRIANGULAR_FEE_BPS",
            value=10,
            value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
            description="Fee per leg in basis points.",
        )
        # commit so the second session / second call sees it
        await session.commit()

    async with repo_factory() as session:
        row = await repo.get(session, "TRIANGULAR_FEE_BPS")
    assert row is not None
    assert row.key == "TRIANGULAR_FEE_BPS"
    assert row.value_type == AppSettingValueType.INT
    assert row.value_json == 10  # JSON column round-trips int as int
    assert row.category == AppSettingCategory.TRIANGULAR
    assert row.version == 0  # first write -> 0


@pytest.mark.asyncio
async def test_upsert_existing_key_bumps_version_and_writes_history(
    repo_factory,
) -> None:
    repo = await _import_repo()
    async with repo_factory() as session:
        await repo.upsert(
            session,
            key="TRIANGULAR_FEE_BPS",
            value=10,
            value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()

    async with repo_factory() as session:
        await repo.upsert(
            session,
            key="TRIANGULAR_FEE_BPS",
            value=20,
            value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
            actor="boris",
            reason="bumped for testnet smoke",
        )
        await session.commit()

    async with repo_factory() as session:
        row = await repo.get(session, "TRIANGULAR_FEE_BPS")
        hist = (
            await session.execute(
                select(AppSettingHistory)
                .where(AppSettingHistory.key == "TRIANGULAR_FEE_BPS")
                .order_by(AppSettingHistory.created_at)
            )
        ).scalars().all()

    assert row is not None
    assert row.value_json == 20
    assert row.version == 1
    assert row.updated_by == "boris"

    # History: first write records the seed (old=None, new=10); second
    # write records the bump (old=10, new=20).
    assert len(hist) == 2
    assert hist[0].old_value_json is None
    assert hist[0].new_value_json == 10
    assert hist[0].actor == "system"  # default
    assert hist[1].old_value_json == 10
    assert hist[1].new_value_json == 20
    assert hist[1].actor == "boris"
    assert hist[1].reason == "bumped for testnet smoke"


@pytest.mark.asyncio
async def test_list_all_filters_by_category(repo_factory) -> None:
    repo = await _import_repo()
    async with repo_factory() as session:
        await repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=10, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await repo.upsert(
            session, key="MAX_DRAWDOWN_PCT",
            value=15.0, value_type=AppSettingValueType.FLOAT,
            category=AppSettingCategory.RISK,
        )
        await repo.upsert(
            session, key="DRY_RUN",
            value=True, value_type=AppSettingValueType.BOOL,
            category=AppSettingCategory.SYSTEM,
        )
        await session.commit()

    async with repo_factory() as session:
        tri_rows = await repo.list_all(
            session, category=AppSettingCategory.TRIANGULAR
        )
        all_rows = await repo.list_all(session)

    assert {r.key for r in tri_rows} == {"TRIANGULAR_FEE_BPS"}
    assert {r.key for r in all_rows} == {
        "TRIANGULAR_FEE_BPS", "MAX_DRAWDOWN_PCT", "DRY_RUN",
    }


@pytest.mark.asyncio
async def test_delete_removes_row(repo_factory) -> None:
    repo = await _import_repo()
    async with repo_factory() as session:
        await repo.upsert(
            session, key="TRIANGULAR_FEE_BPS",
            value=10, value_type=AppSettingValueType.INT,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()

    async with repo_factory() as session:
        deleted = await repo.delete(session, "TRIANGULAR_FEE_BPS")
        await session.commit()

    assert deleted is True

    async with repo_factory() as session:
        row = await repo.get(session, "TRIANGULAR_FEE_BPS")
    assert row is None


@pytest.mark.asyncio
async def test_delete_missing_returns_false(repo_factory) -> None:
    repo = await _import_repo()
    async with repo_factory() as session:
        deleted = await repo.delete(session, "NOT_THERE")
    assert deleted is False


# ---------------------------------------------------------------------------
# JSON round-trip for non-scalar types
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_value_round_trips(repo_factory) -> None:
    repo = await _import_repo()
    symbols_per_venue = {
        "binance": ["BTC/USDT", "ETH/USDT", "ETH/BTC"],
        "bybit": ["BTC/USDT", "SOL/USDT", "SOL/BTC"],
    }
    async with repo_factory() as session:
        await repo.upsert(
            session,
            key="TRIANGULAR_SYMBOLS_PER_VENUE",
            value=symbols_per_venue,
            value_type=AppSettingValueType.JSON,
            category=AppSettingCategory.TRIANGULAR,
        )
        await session.commit()

    async with repo_factory() as session:
        row = await repo.get(session, "TRIANGULAR_SYMBOLS_PER_VENUE")
    assert row is not None
    assert row.value_type == AppSettingValueType.JSON
    assert row.value_json == symbols_per_venue
