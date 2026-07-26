"""Tests for the triangular run-loop auto-execute wire (Fase 9.4 + 8.7).

The daemon must:
- After each scan_tri_once(), if DRY_RUN=false AND TRIANGULAR_AUTO_EXECUTE=true,
  pick up NEW TriangularOpportunity rows and route them through the
  TriangularExecutor (with BinanceTriangularConnector).
- If DRY_RUN=true, skip auto-execute (paper default; the executor's
  PaperTriangularConnector is invoked manually only).
- If TRIANGULAR_AUTO_EXECUTE=false, skip auto-execute (manual mode:
  the human clicks Execute in the dashboard).
- All branches must still log via structlog and never propagate.

Fase 8.7: the ``auto_execute`` flag is hot-read from the DB-backed
:class:`SettingsService` at the start of each ``auto_execute_pending()``
call via :func:`run_tri_scanner._resolve_auto_execute_flag`. Tests
monkey-patch that helper instead of the pydantic settings singleton
so the DB path stays out of the unit-test boundary.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _fake_settings(*, dry_run: bool) -> MagicMock:
    """Mock for the pydantic ``settings`` module (only DRY_RUN is read
    directly from settings in production). The TRIANGULAR_AUTO_EXECUTE
    value is read from the DB instead, mocked via _resolve_auto_execute_flag.
    """
    s = MagicMock()
    s.DRY_RUN = dry_run
    return s


@contextmanager
def _patch_run(dry_run: bool, auto_execute: bool):
    """Combined patch: settings + DB-backed auto-execute flag.

    Args:
        dry_run: value for ``settings.DRY_RUN`` (the safety gate).
        auto_execute: value for the DB-backed TRIANGULAR_AUTO_EXECUTE.

    Yields the imports needed inside the with-block.
    """
    from app.services import run_tri_scanner

    with patch.object(run_tri_scanner, "settings", _fake_settings(dry_run=dry_run)):
        with patch.object(
            run_tri_scanner,
            "_resolve_auto_execute_flag",
            AsyncMock(return_value=auto_execute),
        ):
            yield run_tri_scanner


@pytest.mark.asyncio
async def test_auto_execute_invokes_executor_when_dry_run_false_and_auto_true() -> None:
    """A NEW TriangularOpportunity row must trigger executor.execute_triangle()."""
    fake_opp = MagicMock()
    fake_opp.id = "opp-1"
    fake_opp.venue = "binanceusdm"
    fake_opp.leg0_symbol = "USDT/BTC"
    fake_opp.leg1_symbol = "BTC/ETH"
    fake_opp.leg2_symbol = "ETH/USDT"
    fake_opp.edge_bps = Decimal("100")
    fake_opp.gross_edge_bps = Decimal("115")
    fake_opp.suggested_size_usdt = Decimal("100")

    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock(return_value=MagicMock(success=True))

    with _patch_run(dry_run=False, auto_execute=True) as run_tri_scanner:
        with patch.object(run_tri_scanner, "_fetch_pending_cycles", AsyncMock(return_value=[fake_opp])):
            with patch.object(run_tri_scanner, "_build_executor", return_value=fake_executor):
                await run_tri_scanner.auto_execute_pending()

    assert fake_executor.execute_triangle.await_count == 1


@pytest.mark.asyncio
async def test_auto_execute_skipped_when_dry_run_true() -> None:
    """In DRY_RUN mode we only publish; the executor never runs in auto."""
    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock()

    with _patch_run(dry_run=True, auto_execute=True) as run_tri_scanner:
        with patch.object(run_tri_scanner, "_fetch_pending_cycles", AsyncMock(return_value=[])) as fp:
            with patch.object(run_tri_scanner, "_build_executor", return_value=fake_executor):
                await run_tri_scanner.auto_execute_pending()
        assert fp.await_count == 0
        assert fake_executor.execute_triangle.await_count == 0


@pytest.mark.asyncio
async def test_auto_execute_skipped_when_auto_execute_false() -> None:
    """Manual mode: pending cycles stay NEW; no executor call."""
    with _patch_run(dry_run=False, auto_execute=False) as run_tri_scanner:
        with patch.object(run_tri_scanner, "_fetch_pending_cycles", AsyncMock(return_value=[])) as fp:
            await run_tri_scanner.auto_execute_pending()
        assert fp.await_count == 0


@pytest.mark.asyncio
async def test_auto_execute_marks_row_filled_on_success() -> None:
    """After a successful cycle, the opportunity row flips to EXECUTED."""
    from app.models import TriangularOpportunityStatus

    fake_opp = MagicMock()
    fake_opp.id = "opp-2"
    fake_opp.venue = "binanceusdm"
    fake_opp.leg0_symbol = "USDT/BTC"
    fake_opp.leg1_symbol = "BTC/ETH"
    fake_opp.leg2_symbol = "ETH/USDT"
    fake_opp.edge_bps = Decimal("50")
    fake_opp.gross_edge_bps = Decimal("55")
    fake_opp.suggested_size_usdt = Decimal("100")

    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock(return_value=MagicMock(success=True))

    with _patch_run(dry_run=False, auto_execute=True) as run_tri_scanner:
        with patch.object(run_tri_scanner, "_fetch_pending_cycles", AsyncMock(return_value=[fake_opp])):
            with patch.object(run_tri_scanner, "_build_executor", return_value=fake_executor):
                with patch.object(run_tri_scanner, "_mark_cycle_executed", AsyncMock()) as mark:
                    await run_tri_scanner.auto_execute_pending()
                mark.assert_awaited_once_with("opp-2", TriangularOpportunityStatus.EXECUTED)


@pytest.mark.asyncio
async def test_auto_execute_marks_row_rejected_on_failure() -> None:
    """A failed cycle (success=False) flips the row to REJECTED."""
    from app.models import TriangularOpportunityStatus

    fake_opp = MagicMock()
    fake_opp.id = "opp-3"
    fake_opp.venue = "binanceusdm"
    fake_opp.leg0_symbol = "USDT/BTC"
    fake_opp.leg1_symbol = "BTC/ETH"
    fake_opp.leg2_symbol = "ETH/USDT"
    fake_opp.edge_bps = Decimal("50")
    fake_opp.gross_edge_bps = Decimal("55")
    fake_opp.suggested_size_usdt = Decimal("100")

    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock(
        return_value=MagicMock(success=False, error="leg break"),
    )

    with _patch_run(dry_run=False, auto_execute=True) as run_tri_scanner:
        with patch.object(run_tri_scanner, "_fetch_pending_cycles", AsyncMock(return_value=[fake_opp])):
            with patch.object(run_tri_scanner, "_build_executor", return_value=fake_executor):
                with patch.object(run_tri_scanner, "_mark_cycle_executed", AsyncMock()) as mark:
                    await run_tri_scanner.auto_execute_pending()
                mark.assert_awaited_once_with("opp-3", TriangularOpportunityStatus.REJECTED)


@pytest.mark.asyncio
async def test_auto_execute_survives_executor_exception() -> None:
    """If the executor throws, the daemon logs and continues (no propagate)."""
    fake_opp = MagicMock()
    fake_opp.id = "opp-4"
    fake_opp.venue = "binanceusdm"
    fake_opp.leg0_symbol = "USDT/BTC"
    fake_opp.leg1_symbol = "BTC/ETH"
    fake_opp.leg2_symbol = "ETH/USDT"
    fake_opp.edge_bps = Decimal("50")
    fake_opp.gross_edge_bps = Decimal("55")
    fake_opp.suggested_size_usdt = Decimal("100")

    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock(side_effect=RuntimeError("ccxt down"))

    with _patch_run(dry_run=False, auto_execute=True) as run_tri_scanner:
        with patch.object(run_tri_scanner, "_fetch_pending_cycles", AsyncMock(return_value=[fake_opp])):
            with patch.object(run_tri_scanner, "_build_executor", return_value=fake_executor):
                # Must NOT raise.
                await run_tri_scanner.auto_execute_pending()


@pytest.mark.asyncio
async def test_resolve_auto_execute_flag_reads_db_on_dry_run_false() -> None:
    """Fase 8.7: the auto-execute flag is hot-read from the DB.

    Verifies that flipping the DB row from `false` to `true` between
    iterations is picked up by the next call (i.e. the flag is NOT
    snapshotted at process start).
    """
    from app.services import run_tri_scanner

    # The implementation must call _resolve_auto_execute_flag at least
    # once during auto_execute_pending.
    fake_settings = _fake_settings(dry_run=False)
    call_count = {"n": 0}

    async def _flipping_resolver() -> bool:
        call_count["n"] += 1
        # First call: False. Second call: True.
        return call_count["n"] >= 2

    with patch.object(run_tri_scanner, "settings", fake_settings):
        with patch.object(
            run_tri_scanner, "_resolve_auto_execute_flag",
            side_effect=_flipping_resolver,
        ):
            # Two calls; one returns false (skipped) and one returns true.
            await run_tri_scanner.auto_execute_pending()
            await run_tri_scanner.auto_execute_pending()

    assert call_count["n"] >= 2
