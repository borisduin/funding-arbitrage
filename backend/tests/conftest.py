"""Top-level pytest configuration.

The ``tests/_support/sync_session.py`` module provides a wrapper
that lets tests use ``db.session_factory()`` without binding to a
per-test asyncio loop. Without this, the lazy async engine in
``app/models`` ends up bound to whichever loop ran the first
test, and subsequent tests fail with ``RuntimeError: Event loop
is closed`` from asyncpg (P-1).

The ``_patch_db_to_sync_session`` autouse fixture below installs
the wrapper on the ``_DBProxy`` class so every module that did
``from app.models import db`` at import time sees the patched
``session_factory`` property. Tests that need a different
(in-memory SQLite) engine override the fixture or use their own
monkeypatch (see e.g. ``test_execution.py`` which has an
``in_memory_db`` fixture that takes precedence).
"""

from __future__ import annotations

import pytest

pytest_plugins = ["pytest_asyncio"]


def pytest_collection_modifyitems(config, items):
    """Placeholder for future collection hooks."""
    pass


@pytest.fixture(autouse=True)
def _patch_db_to_sync_session(request, monkeypatch):
    """Install a sync-session wrapper on ``app.models._DBProxy``.

    Scope is currently the ``test_risk_state_repository`` module --
    the only file that uses ``db.session_factory()`` against the
    global async engine without a per-test in-memory SQLite engine
    override (P-1 flake). Other test files already provide their
    own ``in_memory_db`` / ``app_with_in_memory_db`` / ``repo_factory``
    fixture that monkeypatches ``db`` with a local engine, and those
    are NOT touched by this autouse fixture (the per-test
    monkeypatch runs after this autouse, so it wins for those
    tests).

    For ``test_risk_state_repository`` we also wipe the
    ``risk_state`` singleton table before AND after every test so
    tests start from a known-empty state. The wipe uses a direct
    sync session (not the async wrapper) so it does not depend on
    which loop pytest-asyncio is using for the test body.
    """
    # Only apply to the test_risk_state_repository module.
    if "test_risk_state_repository" not in request.node.fspath.strpath:
        yield
        return

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    from app.core.config import settings
    from app.models import _DBProxy
    from tests._support.sync_session import make_session_factory

    sync_url = settings.DATABASE_URL_SYNC
    if not sync_url:
        raise RuntimeError("DATABASE_URL_SYNC is not configured")

    sync_engine = create_engine(sync_url, poolclass=NullPool, future=True)
    factory = make_session_factory(sync_engine)

    # Patch the ``session_factory`` property on the real ``_DBProxy``
    # class so every module that did ``from app.models import db``
    # at import time sees the sync wrapper via the original proxy
    # reference. Replacing the module-level ``db`` attribute would
    # not reach modules that already imported the proxy.
    def _patched_session_factory(self):
        return factory

    monkeypatch.setattr(
        _DBProxy,
        "session_factory",
        property(_patched_session_factory),
    )

    # Wipe the singleton table BEFORE and AFTER the test using a
    # direct sync session (no async wrapper, no loop dependency).
    SessionLocal = sessionmaker(bind=sync_engine, expire_on_commit=False)

    def _wipe():
        with SessionLocal() as session:
            session.execute(text("DELETE FROM risk_state"))
            session.commit()

    _wipe()
    yield
    _wipe()
