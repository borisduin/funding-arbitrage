"""Pydantic schemas for the ``/settings`` API.

Fase 8.7 -- settings-in-DB.  These DTOs guard the wire format: the
``AppSettingOut`` view masks ``value_json`` for sensitive rows, and the
``AppSettingUpdate`` request validates that ``value`` is consistent
with ``value_type`` before the request reaches the service layer.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.models import AppSettingCategory, AppSettingValueType


class AppSettingOut(BaseModel):
    """One row returned by ``GET /settings`` and ``GET /settings/{key}``.

    ``value`` is the de-serialised python object (NOT a JSON string).
    For sensitive rows the response masks the value with the string
    ``"********"`` so we don't leak secrets via the API.
    """
    key: str
    value: Any
    value_type: AppSettingValueType
    category: AppSettingCategory
    description: str | None = None
    is_sensitive: bool
    version: int
    updated_by: str | None = None
    updated_at: datetime
    created_at: datetime


class AppSettingUpdate(BaseModel):
    """PUT body for ``PUT /settings/{key}``.

    ``value`` MUST match ``value_type``:
        - INT / FLOAT / BOOL / STRING / LIST are checked by the service
          layer (``_validate_value``); Pydantic only enforces that the
          JSON itself parses.
        - JSON accepts any dict/list (scalar JSON values are rejected
          at the service layer with HTTP 400).

    We intentionally do NOT validate ``value`` shape at the Pydantic
    layer -- that would surface as a 422 (Unprocessable Entity) and
    hide the precise domain reason from the operator.  We want a 400
    with the service-layer message (``value must be an integer for
    value_type=int; got str``) so the frontend can show it inline.
    """
    value: Any
    value_type: AppSettingValueType
    category: AppSettingCategory
    description: str | None = None
    actor: str = Field(default="operator", description="Who is editing (audit trail).")
    reason: str | None = Field(default=None, max_length=512)


class AppSettingHistoryOut(BaseModel):
    """One audit row returned by ``GET /settings/{key}/history``."""
    id: str
    key: str
    old_value: Any | None
    new_value: Any
    actor: str
    reason: str | None
    changed_at: datetime


def to_out(row, masked: bool = False) -> AppSettingOut:
    """Build the wire DTO from an :class:`AppSetting` ORM row."""
    value = "********" if (masked or row.is_sensitive) else row.value_json
    return AppSettingOut(
        key=row.key,
        value=value,
        value_type=row.value_type,
        category=row.category,
        description=row.description,
        is_sensitive=row.is_sensitive,
        version=row.version,
        updated_by=row.updated_by,
        updated_at=row.updated_at,
        created_at=row.created_at,
    )


def history_to_out(history_row) -> AppSettingHistoryOut:
    """Build the wire DTO from an :class:`AppSettingHistory` ORM row."""
    return AppSettingHistoryOut(
        id=history_row.id,
        key=history_row.key,
        old_value=history_row.old_value_json,
        new_value=history_row.new_value_json,
        actor=history_row.actor,
        reason=history_row.reason,
        changed_at=history_row.created_at,
    )
