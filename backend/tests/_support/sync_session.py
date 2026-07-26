"""Sync-session wrapper for tests.

The ``app.models.db`` singleton exposes a lazy async engine
(``asyncpg``) that binds to whichever event loop first calls
``db.session_factory()``. In production this is fine because
uvicorn / FastAPI keeps one loop for the lifetime of the process.
In tests, however, pytest-asyncio creates a per-test loop and
the engine ends up bound to a closed loop after the first test
that uses it -- raising ``RuntimeError: Event loop is closed``
from asyncpg in subsequent tests (P-1).

This module provides a drop-in replacement that uses a sync
``psycopg2`` engine with ``NullPool`` and a thin async wrapper
that delegates every method to the sync session via
``asyncio.to_thread``. The wrapper is API-compatible with
``AsyncSession`` for the small set of operations the test suite
uses (``async with``, ``execute``, ``commit``, ``rollback``).
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


class SyncSessionWrapper:
    """Async-compatible wrapper around a sync ``sqlalchemy.orm.Session``.

    The wrapper is itself an async context manager. The methods that
    tests call (``execute``, ``commit``, ``rollback``) are coroutines
    that delegate to the sync session via ``asyncio.to_thread``, so
    the calling test code does not need to change.
    """

    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    async def __aenter__(self) -> "SyncSessionWrapper":
        # The sync session's __enter__ is synchronous; we mirror it
        # so ``async with sync_session() as session:`` works.
        self._sync.__enter__()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool | None:
        # Mirror the sync ``Session.__exit__`` semantics: forward
        # the exception (or None) to rollback/commit, then CLOSE
        # the session so the underlying connection is returned to
        # the pool. With NullPool the connection is closed rather
        # than pooled, but the explicit ``close()`` matters either
        # way -- without it, async wrappers leak the connection
        # and the test process exits with ``RuntimeWarning: coroutine
        # 'Connection._cancel' was never awaited``.
        if exc_type is not None:
            result = await asyncio.to_thread(
                self._sync.__exit__, exc_type, exc, tb
            )
        else:
            result = await asyncio.to_thread(
                self._sync.__exit__, None, None, None
            )
        # Always close after commit/rollback. ``Session.close()``
        # is idempotent so this is safe even if the user already
        # called ``await session.close()`` explicitly.
        await asyncio.to_thread(self._sync.close)
        return result

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        """Delegate ``session.execute(stmt)`` to the sync session."""
        return await asyncio.to_thread(self._sync.execute, *args, **kwargs)

    async def commit(self) -> None:
        """Delegate ``session.commit()`` to the sync session."""
        await asyncio.to_thread(self._sync.commit)

    async def rollback(self) -> None:
        """Delegate ``session.rollback()`` to the sync session."""
        await asyncio.to_thread(self._sync.rollback)

    async def close(self) -> None:
        """Delegate ``session.close()`` to the sync session."""
        await asyncio.to_thread(self._sync.close)

    # Allow attribute access to fall through to the underlying sync
    # session for methods we do not explicitly wrap. Tests rarely
    # need this, but it is a safety valve for new code.
    def __getattr__(self, name: str) -> Any:
        return getattr(self._sync, name)


def make_session_factory(sync_engine: Engine):
    """Return a callable that produces a fresh ``SyncSessionWrapper``
    on each invocation. The wrapper holds a sync session bound to
    ``sync_engine``; the session is closed when the wrapper's
    ``__aexit__`` is called.
    """
    from sqlalchemy.orm import sessionmaker

    SessionLocal = sessionmaker(
        bind=sync_engine,
        expire_on_commit=False,
        class_=Session,
    )

    def factory() -> SyncSessionWrapper:
        return SyncSessionWrapper(SessionLocal())

    return factory


__all__ = ["SyncSessionWrapper", "make_session_factory"]
