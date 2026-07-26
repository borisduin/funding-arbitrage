"""Test-only package for shared helpers.

Currently hosts the sync-session wrapper that allows tests to use
``db.session_factory()`` without binding to a per-test asyncio loop
(see ``sync_session.py`` for the rationale and PENDING.md P-1 for
the full context).
"""
