"""Integration tests for the /settings endpoints.

Coverage:
    - GET   /settings (with and without category filter)
    - GET   /settings/{key} (200 + 404)
    - PUT   /settings/{key} (success + 400 on type mismatch)
    - DELETE /settings/{key} (204 + 404)
    - POST  /settings/{key}/reload
    - POST  /settings/reload-all
    - GET   /settings/{key}/history

The endpoints talk to ``app.models.db.session_factory()``; the test
fixture monkey-patches the module-level singleton so the same proxy
that the production code uses reaches the in-memory DB.
"""
from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import create_app
from app.models import (
    Base,
)


@pytest_asyncio.fixture
async def client(monkeypatch: pytest.MonkeyPatch):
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

        async def dispose(self):
            pass

    import app.models as models_mod
    monkeypatch.setattr(models_mod, "_db", _Stub(factory))

    app = create_app()

    # Bootstrap defaults manually so the tests see the seeded rows.
    # (We don't run the FastAPI lifespan because ``ASGITransport`` does
    # not trigger it -- this is the standard testing workaround.)
    from app.api.settings import _service as settings_service
    async with factory() as session:
        await settings_service().bootstrap_defaults(session)
        await session.commit()

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    await engine.dispose()


# ---------------------------------------------------------------------------
# list / get
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_settings_seeds_defaults_on_startup(client) -> None:
    resp = await client.get("/settings")
    assert resp.status_code == 200
    keys = {r["key"] for r in resp.json()}
    assert "DRY_RUN" in keys
    assert "TRIANGULAR_FEE_BPS" in keys
    assert "MAX_DRAWDOWN_PCT" in keys


@pytest.mark.asyncio
async def test_list_settings_filters_by_category(client) -> None:
    resp = await client.get("/settings?category=triangular")
    assert resp.status_code == 200
    rows = resp.json()
    assert rows  # the bootstrap seeds several triangular keys
    assert all(r["category"] == "triangular" for r in rows)


@pytest.mark.asyncio
async def test_get_setting_returns_row(client) -> None:
    resp = await client.get("/settings/TRIANGULAR_FEE_BPS")
    assert resp.status_code == 200
    body = resp.json()
    assert body["key"] == "TRIANGULAR_FEE_BPS"
    assert body["value"] == 10
    assert body["value_type"] == "int"
    assert body["category"] == "triangular"


@pytest.mark.asyncio
async def test_get_setting_404_when_unknown(client) -> None:
    resp = await client.get("/settings/DOES_NOT_EXIST")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# upsert
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_put_updates_value_and_writes_audit(client) -> None:
    body = {
        "value": 15,
        "value_type": "int",
        "category": "triangular",
        "actor": "boris",
        "reason": "test bump",
    }
    resp = await client.put("/settings/TRIANGULAR_FEE_BPS", json=body)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["value"] == 15
    assert payload["updated_by"] == "boris"
    assert payload["version"] == 1  # 1 update post-bootstrap

    # History shows the bump.
    hist = (await client.get("/settings/TRIANGULAR_FEE_BPS/history")).json()
    assert hist[0]["reason"] == "test bump"
    assert hist[0]["old_value"] == 10
    assert hist[0]["new_value"] == 15


@pytest.mark.asyncio
async def test_put_returns_400_on_type_mismatch(client) -> None:
    body = {
        "value": "not-an-int",
        "value_type": "int",
        "category": "triangular",
    }
    resp = await client.put("/settings/TRIANGULAR_FEE_BPS", json=body)
    assert resp.status_code == 400
    # Either message is acceptable: the service layer says
    # "value_type mismatch: expected int, got str" or "expected int".
    detail = resp.json()["detail"]
    assert "int" in detail


@pytest.mark.asyncio
async def test_put_returns_400_on_negative_int(client) -> None:
    body = {
        "value": -5,
        "value_type": "int",
        "category": "triangular",
    }
    resp = await client.put("/settings/TRIANGULAR_FEE_BPS", json=body)
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_put_rejects_non_object_for_json_value_type(client) -> None:
    body = {
        "value": "scalar-string",
        "value_type": "json",
        "category": "triangular",
    }
    resp = await client.put("/settings/TRIANGULAR_SYMBOLS_PER_VENUE", json=body)
    assert resp.status_code == 400
    assert "object or array" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_put_creates_new_row_when_key_unknown(client) -> None:
    """PUT is upsert semantics: an unknown key is created."""
    body = {
        "value": ["BTC/USDT", "ETH/USDT"],
        "value_type": "list",
        "category": "triangular",
        "description": "symbols under watch",
    }
    resp = await client.put("/settings/TRIANGULAR_NEW_KEY", json=body)
    assert resp.status_code == 200, resp.text
    # Re-fetch via GET to confirm persistence.
    resp2 = await client.get("/settings/TRIANGULAR_NEW_KEY")
    assert resp2.status_code == 200
    assert resp2.json()["value"] == ["BTC/USDT", "ETH/USDT"]


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_removes_row(client) -> None:
    resp = await client.delete("/settings/TRIANGULAR_FEE_BPS")
    assert resp.status_code == 204
    resp2 = await client.get("/settings/TRIANGULAR_FEE_BPS")
    assert resp2.status_code == 404


@pytest.mark.asyncio
async def test_delete_unknown_returns_404(client) -> None:
    resp = await client.delete("/settings/NOT_THERE")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# reload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reload_setting_returns_current_state(client) -> None:
    resp = await client.post("/settings/TRIANGULAR_FEE_BPS/reload")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_reload_unknown_returns_404(client) -> None:
    resp = await client.post("/settings/NOT_THERE/reload")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_reload_all_returns_204(client) -> None:
    resp = await client.post("/settings/reload-all")
    assert resp.status_code == 204


# ---------------------------------------------------------------------------
# history
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_history_records_each_update(client) -> None:
    for v in (15, 20, 25):
        await client.put(
            "/settings/TRIANGULAR_FEE_BPS",
            json={"value": v, "value_type": "int", "category": "triangular",
                  "actor": "boris", "reason": f"bump to {v}"},
        )
    hist = (await client.get("/settings/TRIANGULAR_FEE_BPS/history?limit=10")).json()
    # Newest first; expected newest values: 25 (over 20)
    assert hist[0]["new_value"] == 25
    assert hist[0]["old_value"] == 20
    assert hist[1]["new_value"] == 20
    assert hist[1]["old_value"] == 15


@pytest.mark.asyncio
async def test_history_unknown_key_returns_empty_list(client) -> None:
    """No history for a key that has never been set."""
    resp = await client.get("/settings/NOT_THERE/history")
    assert resp.status_code == 200
    assert resp.json() == []
