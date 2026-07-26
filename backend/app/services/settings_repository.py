"""SettingsRepository -- thin SQLAlchemy CRUD over ``app_settings``.

Implements:
    - ``get(session, key)`` -> AppSetting or None
    - ``list_all(session, category=None)`` -> list[AppSetting]
    - ``upsert(session, key, value, value_type, category, ...)`` -> AppSetting
      (writes a single AppSetting row + an AppSettingHistory audit row in
      the same transaction; bumps ``version`` on update).
    - ``delete(session, key)`` -> bool

Fase 8.7 -- settings-in-DB. Designed to be called from
:class:`app.services.settings_service.SettingsService`, not directly by
request handlers. Keep all type coercion and validation in the service
layer; this module is the dumb persistence CRUD on top of SQLAlchemy.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AppSetting,
    AppSettingCategory,
    AppSettingHistory,
    AppSettingValueType,
)


class SettingsRepository:
    """CRUD on ``app_settings`` + ``app_settings_history``."""

    async def get(
        self,
        session: AsyncSession,
        key: str,
    ) -> AppSetting | None:
        return await session.get(AppSetting, key)

    async def list_all(
        self,
        session: AsyncSession,
        category: AppSettingCategory | None = None,
    ) -> Sequence[AppSetting]:
        stmt = select(AppSetting).order_by(AppSetting.key)
        if category is not None:
            stmt = stmt.where(AppSetting.category == category)
        result = await session.execute(stmt)
        return result.scalars().all()

    async def upsert(
        self,
        session: AsyncSession,
        key: str,
        value: Any,
        value_type: AppSettingValueType,
        category: AppSettingCategory,
        description: str | None = None,
        is_sensitive: bool = False,
        actor: str = "system",
        reason: str | None = None,
    ) -> AppSetting:
        """Insert or update a single setting row.

        Always writes an :class:`AppSettingHistory` audit entry.  On
        update, ``version`` increments; ``updated_by`` reflects ``actor``.
        The caller is responsible for ``session.commit()``.
        """
        existing = await session.get(AppSetting, key)
        old_value: Any | None = None

        if existing is None:
            row = AppSetting(
                key=key,
                value_json=value,
                value_type=value_type,
                category=category,
                description=description,
                is_sensitive=is_sensitive,
                version=0,
                updated_by=actor,
            )
            session.add(row)
            old_value = None
        else:
            # Capture the old value BEFORE mutation so the history row
            # mirrors the change exactly.
            old_value = existing.value_json
            existing.value_json = value
            existing.value_type = value_type
            existing.category = category
            if description is not None:
                existing.description = description
            existing.is_sensitive = is_sensitive
            existing.version = existing.version + 1
            existing.updated_by = actor
            row = existing

        history = AppSettingHistory(
            key=key,
            old_value_json=old_value,
            new_value_json=value,
            actor=actor,
            reason=reason,
        )
        session.add(history)
        # Flush so callers see the new state on the same session
        # without needing an explicit commit.
        await session.flush()
        return row

    async def delete(
        self,
        session: AsyncSession,
        key: str,
    ) -> bool:
        existing = await session.get(AppSetting, key)
        if existing is None:
            return False
        await session.delete(existing)
        await session.flush()
        return True
