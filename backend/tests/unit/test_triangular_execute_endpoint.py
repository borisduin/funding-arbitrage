"""Tests for POST /api/triangular-execute (Fase 9.5).

The endpoint accepts a JSON body {opportunity_id, notional_usdt,
confirmation} and routes the request through TriangularExecutor.execute_triangle
with the appropriate live connector (Binance, when DRY_RUN=false).

In DRY_RUN mode, the endpoint still accepts the request (so the
frontend works) but routes through PaperTriangularConnector so the
operator can verify the round-trip without real money.

In live mode with TRIANGULAR_AUTO_EXECUTE=true, the daemon handles
cycles automatically; this endpoint still works (manual override
during a freeze), but a 409 conflict is returned.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _opp_row_mock(opp_id: str = "opp-1"):
    opp = MagicMock()
    opp.id = opp_id
    opp.venue = "binanceusdm"
    opp.leg0_symbol = "USDT/BTC"
    opp.leg1_symbol = "BTC/ETH"
    opp.leg2_symbol = "ETH/USDT"
    opp.edge_bps = Decimal("60")
    opp.gross_edge_bps = Decimal("70")
    opp.suggested_size_usdt = Decimal("100")
    return opp


@pytest.mark.asyncio
async def test_execute_endpoint_dispatches_to_executor() -> None:
    """Happy path: execute POST returns success=True and the cycle_tag."""
    from app.api import triangular as tri_api

    opp = _opp_row_mock()
    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock(
        return_value=MagicMock(success=True, leg_outcomes=(), unwound_legs=(),
                                estimated_pnl_usdt=Decimal("0.50")),
    )

    fake_settings = MagicMock()
    fake_settings.DRY_RUN = True
    fake_settings.TRIANGULAR_AUTO_EXECUTE = False

    with patch.object(tri_api, "settings", fake_settings):
        with patch.object(tri_api, "_load_opportunity_by_id", AsyncMock(return_value=opp)):
            with patch.object(tri_api, "_build_paper_executor", return_value=fake_executor):
                with patch.object(tri_api, "_mark_cycle_executed", AsyncMock(return_value=None)):
                    with patch.object(tri_api, "_extract_cycle_tag_for_opportunity", AsyncMock(return_value="aabbcc")):
                        result = await tri_api.execute_triangular_impl(
                            opportunity_id="opp-1",
                            notional_usdt=Decimal("50"),
                            confirmation="EXECUTE",
                        )

    assert result.success is True
    assert fake_executor.execute_triangle.await_count == 1


@pytest.mark.asyncio
async def test_execute_endpoint_returns_404_when_opportunity_missing() -> None:
    """Unknown opportunity_id -> 404 (HTTPException)."""
    from app.api import triangular as tri_api

    with patch.object(tri_api, "_load_opportunity_by_id", AsyncMock(return_value=None)):
        with pytest.raises(Exception) as ei:
            await tri_api.execute_triangular_impl(
                opportunity_id="missing",
                notional_usdt=Decimal("10"),
                confirmation="EXECUTE",
            )
    # FastAPI's HTTPException has .status_code
    assert getattr(ei.value, "status_code", None) == 404


@pytest.mark.asyncio
async def test_execute_endpoint_returns_409_when_auto_execute_enabled() -> None:
    """If TRIANGULAR_AUTO_EXECUTE=true, manual execute is rejected (409)."""
    from app.api import triangular as tri_api

    fake_settings = MagicMock()
    fake_settings.DRY_RUN = False
    fake_settings.TRIANGULAR_AUTO_EXECUTE = True

    with patch.object(tri_api, "settings", fake_settings):
        with pytest.raises(Exception) as ei:
            await tri_api.execute_triangular_impl(
                opportunity_id="opp-x",
                notional_usdt=Decimal("10"),
                confirmation="EXECUTE",
            )
    assert getattr(ei.value, "status_code", None) == 409


@pytest.mark.asyncio
async def test_execute_endpoint_routes_through_paper_in_dry_run() -> None:
    """In DRY_RUN we still let the request through (paper), but the
    response is annotated as DRY_RUN so the frontend can show that
    no live orders were placed.
    """
    from app.api import triangular as tri_api

    opp = _opp_row_mock()
    fake_executor = MagicMock()
    fake_executor.execute_triangle = AsyncMock(
        return_value=MagicMock(success=True, leg_outcomes=(), unwound_legs=(),
                                estimated_pnl_usdt=None),
    )

    fake_settings = MagicMock()
    fake_settings.DRY_RUN = True
    fake_settings.TRIANGULAR_AUTO_EXECUTE = False

    with patch.object(tri_api, "settings", fake_settings):
        with patch.object(tri_api, "_load_opportunity_by_id", AsyncMock(return_value=opp)):
            with patch.object(tri_api, "_build_paper_executor", return_value=fake_executor) as paper_builder:
                with patch.object(tri_api, "_mark_cycle_executed", AsyncMock(return_value=None)) as mark:
                    with patch.object(tri_api, "_extract_cycle_tag_for_opportunity", AsyncMock(return_value="aabbcc")):
                        result = await tri_api.execute_triangular_impl(
                            opportunity_id="opp-1",
                            notional_usdt=Decimal("10"),
                            confirmation="EXECUTE",
                        )

    # In DRY_RUN, success=true but dry_run=true so the frontend can
    # show the paper-trade badge.
    assert result.success is True
    assert result.dry_run is True
    assert paper_builder.call_count == 1
    assert mark.call_count == 1


@pytest.mark.asyncio
async def test_execute_endpoint_requires_confirmation_string() -> None:
    """Missing/wrong confirmation -> 400. We use 'EXECUTE' (uppercase)
    as the guard string to prevent the frontend's Confirm button from
    being short-circuited by stale UI state.
    """
    from app.api import triangular as tri_api

    fake_settings = MagicMock()
    fake_settings.DRY_RUN = True
    fake_settings.TRIANGULAR_AUTO_EXECUTE = False

    with patch.object(tri_api, "settings", fake_settings):
        with pytest.raises(Exception) as ei:
            await tri_api.execute_triangular_impl(
                opportunity_id="opp-1",
                notional_usdt=Decimal("10"),
                confirmation="execute",  # lowercase -> rejected
            )
    assert getattr(ei.value, "status_code", None) == 400
