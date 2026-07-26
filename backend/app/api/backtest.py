"""Backtest API (Fase 9.7).

Replays persisted opportunities as if they had been entered, and
computes a synthetic PnL curve + trade-by-trade table. Uses the existing
Opportunity table as the source of truth for "what signals the system
emitted"; the actual fills are simulated via a deterministic policy
(enter at detected_at, hold for ``hold_hours``, exit at detected+hold).

Why this exists:
- No real historical fill data exists (we are pre-launch).
- The Opportunity log is the only real artifact we have.
- This gives the frontend a "backtest view" that reflects what the
  system WOULD have done with the signals it produced, with a few
  transparent knobs (hold_hours, slippage_pct, fee_pct).

Knobs (query params):
  * ``since``  ISO date string, default = 30 days ago.
  * ``until``  ISO date string, default = now.
  * ``hold_hours``  hours to hold each synthetic trade, default = 8.
                   The default matches the Opportunity.expires_at window
                   so a trade entered on a fresh signal closes when the
                   signal would have expired.
  * ``slippage_pct``  one-way slippage in percent, default 0.05.
  * ``fee_pct``  round-trip fee in percent, default 0.10 (taker both legs).

Response shape:
    {
        "since": "...",
        "until": "...",
        "hold_hours": 8,
        "slippage_pct": 0.05,
        "fee_pct": 0.10,
        "n_trades": 42,
        "summary": {
            "total_pnl_usd": "12.34",
            "win_rate": 0.62,
            "avg_pnl_usd": "0.29",
            "max_drawdown_usd": "-3.10"
        },
        "trades": [
            {
                "id": "...",
                "asset": "BTC",
                "long_venue": "...",
                "short_venue": "...",
                "entered_at": "...",
                "exited_at": "...",
                "net_apr_pct": 25.0,
                "synthetic_pnl_usd": "0.42",
                "exit_reason": "hold_expired"
            }
        ]
    }

The numbers are SYNTHETIC. The endpoint is labeled
``/backtest/synthetic`` in the router to make this explicit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.models import Opportunity, OpportunityStatus, db

router = APIRouter()


class SyntheticTrade(BaseModel):
    id: str
    asset: str
    long_venue: str
    short_venue: str
    entered_at: str
    exited_at: str
    notional_usd: float
    net_apr_pct: float
    synthetic_pnl_usd: float
    exit_reason: str


class BacktestSummary(BaseModel):
    total_pnl_usd: float
    n_trades: int
    n_wins: int
    n_losses: int
    win_rate: float
    avg_pnl_usd: float
    max_drawdown_usd: float


class BacktestResult(BaseModel):
    since: str
    until: str
    hold_hours: int
    slippage_pct: float
    fee_pct: float
    n_trades: int
    summary: BacktestSummary
    trades: list[SyntheticTrade]


def _parse_iso_date(s: str | None, default: datetime) -> datetime:
    if not s:
        return default
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return default


async def run_synthetic_backtest(
    *,
    since: datetime,
    until: datetime,
    hold_hours: int,
    slippage_pct: float,
    fee_pct: float,
    notional_usd: Decimal,
) -> BacktestResult:
    """Core backtest worker (no FastAPI dependencies, testable in isolation).

    Each persisted Opportunity becomes one synthetic trade. The trade
    PnL is computed from the opportunity's net_apr_pct over the hold
    window, minus slippage and fees. Both legs are assumed to fill at
    the opportunity's net_apr_pct (a deliberate simplification: we
    don't model mark-price drift inside the hold because the data we
    have is the snapshot, not a tick tape).
    """
    async with db.session_factory() as session:
        rows = (await session.execute(
            select(Opportunity)
            .where(
                Opportunity.status == OpportunityStatus.NEW,
                Opportunity.created_at >= since,
                Opportunity.created_at <= until,
            )
            .order_by(Opportunity.created_at.asc())
        )).scalars().all()

    trades: list[SyntheticTrade] = []
    total_pnl = Decimal("0")
    n_wins = 0
    n_losses = 0
    peak = Decimal("0")
    max_dd = Decimal("0")
    running = Decimal("0")

    for opp in rows:
        entered_at = opp.created_at
        exited_at = entered_at + timedelta(hours=hold_hours)
        # The opportunity's net_apr_pct is annualized; convert to per-window.
        per_window_rate = Decimal(str(opp.net_apr_pct)) / Decimal("100") / Decimal("365") * Decimal("24") * Decimal(hold_hours)
        gross_pnl = notional_usd * per_window_rate
        # Two-way slippage (entry + exit) + round-trip fees.
        cost = notional_usd * (Decimal(str(slippage_pct)) * 2 + Decimal(str(fee_pct))) / Decimal("100")
        net_pnl = gross_pnl - cost
        total_pnl += net_pnl
        running += net_pnl
        if running > peak:
            peak = running
        dd = running - peak
        if dd < max_dd:
            max_dd = dd
        if net_pnl > 0:
            n_wins += 1
        elif net_pnl < 0:
            n_losses += 1
        trades.append(SyntheticTrade(
            id=opp.id,
            asset=opp.asset,
            long_venue=opp.long_venue,
            short_venue=opp.short_venue,
            entered_at=entered_at.isoformat() if entered_at else "",
            exited_at=exited_at.isoformat(),
            notional_usd=float(notional_usd),
            net_apr_pct=float(opp.net_apr_pct),
            synthetic_pnl_usd=float(net_pnl),
            exit_reason="hold_expired",
        ))

    n = len(trades)
    summary = BacktestSummary(
        total_pnl_usd=float(total_pnl),
        n_trades=n,
        n_wins=n_wins,
        n_losses=n_losses,
        win_rate=(n_wins / n) if n else 0.0,
        avg_pnl_usd=float(total_pnl / n) if n else 0.0,
        max_drawdown_usd=float(max_dd),
    )

    return BacktestResult(
        since=since.isoformat(),
        until=until.isoformat(),
        hold_hours=hold_hours,
        slippage_pct=slippage_pct,
        fee_pct=fee_pct,
        n_trades=n,
        summary=summary,
        trades=trades,
    )


@router.get(
    "/backtest/synthetic",
    response_model=BacktestResult,
    tags=["backtest"],
)
async def backtest_synthetic_endpoint(
    since: str | None = Query(default=None, description="ISO date; default 30 days ago."),
    until: str | None = Query(default=None, description="ISO date; default now."),
    hold_hours: int = Query(default=8, ge=1, le=168, description="Synthetic hold window in hours."),
    slippage_pct: float = Query(default=0.05, ge=0.0, le=5.0, description="One-way slippage in percent."),
    fee_pct: float = Query(default=0.10, ge=0.0, le=5.0, description="Round-trip fee in percent."),
    notional_usd: float = Query(default=100.0, gt=0.0, description="Per-trade notional in USD (synthetic)."),
) -> BacktestResult:
    """Replay persisted opportunities as synthetic trades.

    The numbers are NOT live PnL. They are what the system WOULD have
    earned if every persisted signal had been entered at the detected
    time and held for ``hold_hours``. Use this to sanity-check the
    signal stream before flipping DRY_RUN=false.
    """
    now = datetime.now(UTC)
    since_dt = _parse_iso_date(since, now - timedelta(days=30))
    until_dt = _parse_iso_date(until, now)
    return await run_synthetic_backtest(
        since=since_dt,
        until=until_dt,
        hold_hours=hold_hours,
        slippage_pct=slippage_pct,
        fee_pct=fee_pct,
        notional_usd=Decimal(str(notional_usd)),
    )


__all__ = [
    "router",
    "backtest_synthetic_endpoint",
    "run_synthetic_backtest",
    "BacktestResult",
    "BacktestSummary",
    "SyntheticTrade",
]
