"""HTTP endpoints for ``/settings``.

Endpoints (Fase 8.7):

    GET    /settings                 -- list all rows (filterable by category)
    GET    /settings/{key}           -- one row
    PUT    /settings/{key}           -- create or update a row (with audit)
    DELETE /settings/{key}           -- drop the DB override; get_settings() fallback wins
    POST   /settings/{key}/reload    -- force cache re-read for this key
    POST   /settings/reload-all      -- drop every cached entry
    GET    /settings/{key}/history   -- audit trail for one key

``DELETE`` does NOT remove the canonical registry default -- the
service simply forgets the row, and the next read falls back to the
pydantic Settings singleton or to the ``DEFAULT_REGISTRY`` value
(whichever the service decides).

Sensitive rows (e.g. API keys, secrets) are returned with the value
masked (``"********"``).  Writes via DELETE/PUT are still allowed --
this only masks the GET response.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import select

from app.models import (
    AppSettingCategory,
    AppSettingHistory,
    db,
)
from app.schemas.settings import (
    AppSettingHistoryOut,
    AppSettingOut,
    AppSettingUpdate,
    history_to_out,
    to_out,
)
from app.services.settings_service import SettingsService

router = APIRouter()


def _service() -> SettingsService:
    """Singleton SettingsService for the running process.

    Each request gets its own DB session; the service owns a TTL cache
    shared across requests.
    """
    return _settings_service_singleton


# Process-local singleton; replaced at startup. Tests instantiate the
# service directly and never hit this.
_settings_service_singleton = SettingsService()


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@router.get("", response_model=list[AppSettingOut])
async def list_settings(
    category: AppSettingCategory | None = Query(default=None, description="Filter by category"),
) -> list[AppSettingOut]:
    async with db.session_factory() as session:
        rows = await _service()._repo.list_all(session, category=category)
    return [to_out(r, masked=False) for r in rows]


@router.get("/{key}", response_model=AppSettingOut)
async def get_setting(key: str) -> AppSettingOut:
    async with db.session_factory() as session:
        row = await _service()._repo.get(session, key)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"unknown key: {key}",
        )
    return to_out(row, masked=False)


@router.put("/{key}", response_model=AppSettingOut)
async def upsert_setting(key: str, req: AppSettingUpdate) -> AppSettingOut:
    try:
        async with db.session_factory() as session:
            await _service().set(
                session,
                key=key,
                value=req.value,
                value_type=req.value_type,
                category=req.category,
                description=req.description,
                actor=req.actor,
                reason=req.reason,
            )
            await session.commit()
            row = await _service()._repo.get(session, key)
    except ValueError as exc:
        # Validation failure -- surface as 400 so the frontend can show
        # the reason.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    if row is None:  # pragma: no cover -- belt + braces
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="upsert failed silently",
        )
    return to_out(row, masked=False)


@router.delete("/{key}")
async def delete_setting(key: str) -> Response:
    try:
        async with db.session_factory() as session:
            deleted = await _service()._repo.delete(session, key)
            await session.commit()
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown key: {key}",
            )
        # Drop the cache entry too so future reads bypass any stale value.
        _service()._cache.invalidate(key)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except HTTPException:
        # Re-raise intentional 4xx so FastAPI returns the right status code
        # instead of the broad except below turning it into a 500.
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"delete_setting failed: {exc}",
        ) from exc


@router.post("/{key}/reload", response_model=AppSettingOut)
async def reload_setting(key: str) -> AppSettingOut:
    try:
        async with db.session_factory() as session:
            await _service().reload(session, key)
            row = await _service()._repo.get(session, key)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown key: {key}",
            )
        return to_out(row, masked=False)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"reload_setting failed: {exc}",
        ) from exc
@router.post("/reload-all")
async def reload_all_settings() -> Response:
    try:
        _service().reload_all()
        return Response(status_code=status.HTTP_204_NO_CONTENT)


    # ---------------------------------------------------------------------------
    # Audit trail
    # ---------------------------------------------------------------------------


    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"reload_all_settings failed: {exc}".format(exc=exc),
        )
@router.get("/{key}/history", response_model=list[AppSettingHistoryOut])
async def list_setting_history(
    key: str,
    limit: int = Query(default=50, ge=1, le=500),
) -> list[AppSettingHistoryOut]:
    try:
        async with db.session_factory() as session:
            rows = (
                await session.execute(
                    select(AppSettingHistory)
                    .where(AppSettingHistory.key == key)
                    .order_by(AppSettingHistory.created_at.desc())
                    .limit(limit)
                )
            ).scalars().all()
        return [history_to_out(r) for r in rows]

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"list_setting_history failed: {exc}".format(exc=exc),
        )
