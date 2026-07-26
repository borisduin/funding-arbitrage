"""Tests for app.api.backtest (Fase 9.7 backtest viewer).

The endpoint replays persisted Opportunities as synthetic trades. We
test the pure worker (`run_synthetic_backtest`) with a fake session
that yields controlled rows; the FastAPI wrapper is exercised by the
client-side smoke (not in unit tests).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _opp_row(
    *,
    id: str,
    asset: str,
    long_venue: str,
    short_venue: str,
    net_apr_pct: Decimal,
    created_at: datetime,
    status=None,
):
    """Build a MagicMock that quacks like the SQLAlchemy Opportunity row."""
    if status is None:
        from app.models import OpportunityStatus
        status = OpportunityStatus.NEW
    row = MagicMock()
    row.id = id
    row.asset = asset
    row.long_venue = long_venue
    row.short_venue = short_venue
    row.net_apr_pct = net_apr_pct
    row.created_at = created_at
    row.status = status
    return row


class _AsyncContextManagerMock:
    """Minimal async context manager that returns a pre-built session.

    The tests don't need real DB I/O -- they just need the `async with
    db.session_factory() as session:` block to work. The session's
    ``execute`` is wired separately to the controlled rows.
    """

    def __init__(self, session: MagicMock):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *args):
        return None


def _wire_fake_db(rows: list) -> tuple[MagicMock, MagicMock]:
    """Patch app.api.backtest.db with a session_factory that yields a session
    whose ``execute().scalars().all()`` returns the given rows.

    Returns ``(fake_db, fake_session)`` so tests can inspect both the
    patched ``db`` module and the inner session's ``execute`` call args.

    The production code awaits ``session.execute(...)`` (async), so the
    mock must be an awaitable that resolves to a result with
    ``.scalars().all()``.
    """
    fake_session = MagicMock()

    result = MagicMock()
    result.scalars.return_value.all.return_value = rows

    # AsyncMock for `execute` so we can inspect `call_args` (the
    # production code awaits it). Use a spec-bounded AsyncMock so
    # ``MagicMock().call_args`` is accessible.
    fake_session.execute = AsyncMock(return_value=result)

    factory_mock = MagicMock()
    factory_mock.return_value = _AsyncContextManagerMock(fake_session)
    fake_db = MagicMock()
    fake_db.session_factory = factory_mock
    return fake_db, fake_session


@pytest.mark.asyncio
async def test_run_with_zero_opportunities_returns_empty() -> None:
    """No opportunities in window -> empty trades list, zero summary."""
    from app.api.backtest import run_synthetic_backtest

    fake_db, _ = _wire_fake_db([])

    with patch("app.api.backtest.db", fake_db):
        result = await run_synthetic_backtest(
            since=datetime(2026, 1, 1, tzinfo=UTC),
            until=datetime(2026, 1, 31, tzinfo=UTC),
            hold_hours=8,
            slippage_pct=0.05,
            fee_pct=0.10,
            notional_usd=Decimal("100"),
        )

    assert result.n_trades == 0
    assert result.trades == []
    assert result.summary.total_pnl_usd == 0.0
    assert result.summary.win_rate == 0.0
    assert result.summary.max_drawdown_usd == 0.0


@pytest.mark.asyncio
async def test_run_with_positive_apr_yields_positive_pnl_per_trade() -> None:
    """A 50% APR signal held 8h on $100 notional: gross is positive, minus fees still positive at 50% APR."""
    from app.api.backtest import run_synthetic_backtest

    created = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
    rows = [
        _opp_row(id="o1", asset="BTC", long_venue="binanceusdm", short_venue="bybit",
                 net_apr_pct=Decimal("50.0"), created_at=created),
        _opp_row(id="o2", asset="ETH", long_venue="bybit", short_venue="okx",
                 net_apr_pct=Decimal("30.0"), created_at=created + timedelta(hours=1)),
    ]
    fake_db, _ = _wire_fake_db(rows)

    with patch("app.api.backtest.db", fake_db):
        result = await run_synthetic_backtest(
            since=created - timedelta(days=1),
            until=created + timedelta(days=1),
            hold_hours=8,
            slippage_pct=0.05,
            fee_pct=0.10,
            notional_usd=Decimal("100"),
        )

    assert result.n_trades == 2
    assert result.trades[0].synthetic_pnl_usd > 0
    assert result.trades[0].exit_reason == "hold_expired"
    assert result.trades[0].entered_at == created.isoformat()
    assert result.summary.n_wins == 2
    assert result.summary.n_losses == 0
    assert result.summary.win_rate == 1.0
    assert result.summary.total_pnl_usd > 0


@pytest.mark.asyncio
async def test_run_filters_to_new_status_only() -> None:
    """The query must filter to OpportunityStatus.NEW. We verify the call args."""
    from app.api.backtest import run_synthetic_backtest

    fake_db, fake_session = _wire_fake_db([])

    with patch("app.api.backtest.db", fake_db):
        await run_synthetic_backtest(
            since=datetime(2026, 1, 1, tzinfo=UTC),
            until=datetime(2026, 1, 31, tzinfo=UTC),
            hold_hours=8,
            slippage_pct=0.05,
            fee_pct=0.10,
            notional_usd=Decimal("100"),
        )

    select_stmt = fake_session.execute.call_args[0][0]
    whereclause = str(select_stmt.whereclause) if select_stmt.whereclause is not None else ""
    assert "status" in whereclause, f"query must filter by status; got: {whereclause}"


@pytest.mark.asyncio
async def test_max_drawdown_tracks_equity_curve() -> None:
    """Two positive, then one negative trade -> max DD is the negative leg."""
    from app.api.backtest import run_synthetic_backtest

    created = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
    rows = [
        _opp_row(id="o1", asset="BTC", long_venue="x", short_venue="y",
                 net_apr_pct=Decimal("50.0"), created_at=created),
        _opp_row(id="o2", asset="ETH", long_venue="x", short_venue="y",
                 net_apr_pct=Decimal("50.0"), created_at=created + timedelta(hours=1)),
        _opp_row(id="o3", asset="SOL", long_venue="x", short_venue="y",
                 net_apr_pct=Decimal("-10.0"), created_at=created + timedelta(hours=2)),
    ]
    fake_db, _ = _wire_fake_db(rows)

    with patch("app.api.backtest.db", fake_db):
        result = await run_synthetic_backtest(
            since=created - timedelta(hours=1),
            until=created + timedelta(hours=3),
            hold_hours=8,
            slippage_pct=0.05,
            fee_pct=0.10,
            notional_usd=Decimal("100"),
        )

    assert result.summary.n_wins == 2
    assert result.summary.n_losses == 1
    assert result.summary.max_drawdown_usd <= 0


@pytest.mark.asyncio
async def test_endpoint_worker_called_with_default_params() -> None:
    """The endpoint delegates to run_synthetic_backtest with parsed args."""
    from app.api import backtest as backtest_api

    # No fake_db needed: we mock run_synthetic_backtest directly.
    _ = _wire_fake_db([
        _opp_row(id="o1", asset="BTC", long_venue="a", short_venue="b",
                 net_apr_pct=Decimal("40.0"),
                 created_at=datetime(2026, 1, 1, tzinfo=UTC)),
    ])

    captured: dict = {}

    async def fake_worker(*, since, until, hold_hours, slippage_pct, fee_pct, notional_usd):
        captured["hold_hours"] = hold_hours
        captured["slippage_pct"] = slippage_pct
        captured["fee_pct"] = fee_pct
        captured["notional_usd"] = notional_usd
        return backtest_api.BacktestResult(
            since=since.isoformat(), until=until.isoformat(),
            hold_hours=hold_hours, slippage_pct=slippage_pct, fee_pct=fee_pct,
            n_trades=1,
            summary=backtest_api.BacktestSummary(
                total_pnl_usd=0.5, n_trades=1, n_wins=1, n_losses=0,
                win_rate=1.0, avg_pnl_usd=0.5, max_drawdown_usd=0.0,
            ),
            trades=[],
        )

    with patch("app.api.backtest.run_synthetic_backtest", fake_worker):
        result = await backtest_api.backtest_synthetic_endpoint(
            since=None, until=None,
            hold_hours=12, slippage_pct=0.10, fee_pct=0.20, notional_usd=250.0,
        )

    assert captured["hold_hours"] == 12
    assert captured["slippage_pct"] == 0.10
    assert captured["fee_pct"] == 0.20
    assert captured["notional_usd"] == Decimal("250")
    assert result.n_trades == 1

