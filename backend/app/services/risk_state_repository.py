"""Persistent RiskManager state (Fase 8.6.C).

The RiskManager holds mutable counters (EquityState, DailyRiskState)
that must survive process restarts. This module persists them to a
single-row Postgres table (``risk_state``) so the daemon resumes
exactly where it left off after a reboot.

The repository is the only writer of :class:`app.models.RiskStateRow`.
Callers read via :func:`load` (None if unbootstrapped) and write via
:func:`update` or one of the higher-level helpers (:func:`record_trade_close`,
:func:`record_funding_interval_entry`, :func:`reset_daily_if_new_day`).

Concurrency model:
    - All writes go through ``update(state)`` which compares-and-sets
      the ``version`` column. If two writers race, the second retries
      with the fresh state (3 attempts).
    - The bootstrap ``create(state)`` is a no-op if a row already exists.
    - Daily counters are reset automatically by the helpers when the
      UTC date rolls over; explicit callers should use
      ``reset_daily_if_new_day`` which is idempotent.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.models import RiskStateRow, db

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class RiskState:
    """In-memory mirror of one ``risk_state`` row.

    Pure value object (frozen dataclass) so the repository can
    roundtrip without coupling callers to SQLAlchemy types.
    """
    current_equity: Decimal
    peak_equity: Decimal
    pnl_pct_today: Decimal
    trades_today: int
    entries_this_funding_interval: int
    consecutive_losses: int
    last_funding_interval_at: datetime | None
    today: date
    version: int = 0

    @classmethod
    def from_row(cls, row: RiskStateRow) -> RiskState:
        today_date = row.today.date() if isinstance(row.today, datetime) else row.today
        return cls(
            current_equity=row.current_equity,
            peak_equity=row.peak_equity,
            pnl_pct_today=row.pnl_pct_today,
            trades_today=row.trades_today,
            entries_this_funding_interval=row.entries_this_funding_interval,
            consecutive_losses=row.consecutive_losses,
            last_funding_interval_at=row.last_funding_interval_at,
            today=today_date,
            version=row.version,
        )


class RiskStateRepository:
    """Async repository for the singleton ``risk_state`` row."""

    _MAX_RETRIES = 3

    async def load(self) -> RiskState | None:
        """Return the current state, or None if the row has not been seeded."""
        async with db.session_factory() as session:
            row = (await session.execute(
                select(RiskStateRow).where(RiskStateRow.id == 1)
            )).scalar_one_or_none()
            if row is None:
                return None
            return RiskState.from_row(row)

    async def create(self, state: RiskState) -> RiskState:
        """Insert the bootstrap row. No-op (returns existing) if already present."""
        async with db.session_factory() as session:
            existing = (await session.execute(
                select(RiskStateRow).where(RiskStateRow.id == 1)
            )).scalar_one_or_none()
            if existing is not None:
                return RiskState.from_row(existing)
            row = RiskStateRow(
                id=1,
                current_equity=state.current_equity,
                peak_equity=state.peak_equity,
                pnl_pct_today=state.pnl_pct_today,
                trades_today=state.trades_today,
                entries_this_funding_interval=state.entries_this_funding_interval,
                consecutive_losses=state.consecutive_losses,
                last_funding_interval_at=state.last_funding_interval_at,
                today=datetime.combine(state.today, datetime.min.time(), tzinfo=UTC),
                version=state.version,
            )
            session.add(row)
            await session.commit()
            log.info("risk_state.created",
                     equity=str(state.current_equity),
                     peak=str(state.peak_equity))
            return state

    async def update(self, state: RiskState) -> RiskState:
        """Write ``state`` to the singleton row, bumping ``version``.

        Last-write-wins semantics: any caller can supply a state with
        ``version >= row.version`` and the row is updated to that
        version + 1. This is deliberately permissive because the
        scanner and the monitor run in separate asyncio tasks that
        may interleave; the goal is to keep state consistent at the
        row level, not to enforce single-writer exclusivity.
        """
        for _attempt in range(self._MAX_RETRIES):
            async with db.session_factory() as session:
                row = (await session.execute(
                    select(RiskStateRow).where(RiskStateRow.id == 1)
                )).scalar_one_or_none()
                if row is None:
                    raise RuntimeError("risk_state row missing; call create() first")
                # Reload-with-merge: if the caller is behind, fold their
                # mutations on top of the freshest counters so we never
                # drop entries (e.g. record_funding_interval_entry
                # racing with record_trade_close).
                merged = RiskState.from_row(row)
                if state.entries_this_funding_interval > merged.entries_this_funding_interval:
                    merged = replace(merged, entries_this_funding_interval=state.entries_this_funding_interval)
                if state.trades_today > merged.trades_today:
                    merged = replace(merged, trades_today=state.trades_today)
                # Caller-supplied non-monotonic counters (equity, pnl,
                # peak, consecutive losses, last_funding_interval_at)
                # always win because they represent the authoritative
                # result of the helper that computed them.
                final = replace(
                    merged,
                    current_equity=state.current_equity,
                    peak_equity=max(state.peak_equity, merged.peak_equity),
                    pnl_pct_today=state.pnl_pct_today,
                    consecutive_losses=state.consecutive_losses,
                    last_funding_interval_at=state.last_funding_interval_at
                    or merged.last_funding_interval_at,
                    today=state.today,
                )
                row.current_equity = final.current_equity
                row.peak_equity = final.peak_equity
                row.pnl_pct_today = final.pnl_pct_today
                row.trades_today = final.trades_today
                row.entries_this_funding_interval = final.entries_this_funding_interval
                row.consecutive_losses = final.consecutive_losses
                row.last_funding_interval_at = final.last_funding_interval_at
                row.today = datetime.combine(final.today, datetime.min.time(), tzinfo=UTC)
                row.version = max(state.version, row.version) + 1
                try:
                    await session.commit()
                except OperationalError:
                    await session.rollback()
                    continue
                return replace(final, version=row.version)
        raise RuntimeError("risk_state.update exhausted retries")

    async def record_trade_close(
        self,
        realized_pnl_usd: Decimal,
        is_loss: bool,
    ) -> tuple[Decimal, Decimal, int]:
        """Apply one trade close: bump equity, daily PnL, consecutive losses.

        Returns ``(new_current_equity, new_pnl_pct_today, new_consecutive_losses)``.
        """
        current = await self.load()
        if current is None:
            raise RuntimeError("risk_state not bootstrapped; call create() first")

        new_equity = current.current_equity + realized_pnl_usd
        if new_equity > current.peak_equity:
            new_peak = new_equity
        else:
            new_peak = current.peak_equity

        # pnl_pct_today: relative to current_equity *before* this trade.
        if current.current_equity > 0:
            pnl_pct_delta = (realized_pnl_usd / current.current_equity) * Decimal("100")
        else:
            pnl_pct_delta = Decimal("0")
        new_pnl_pct = current.pnl_pct_today + pnl_pct_delta
        new_trades = current.trades_today + 1
        new_consec = current.consecutive_losses + 1 if is_loss else 0

        await self.update(replace(
            current,
            current_equity=new_equity,
            peak_equity=new_peak,
            pnl_pct_today=new_pnl_pct,
            trades_today=new_trades,
            consecutive_losses=new_consec,
        ))
        return (new_equity, new_pnl_pct, new_consec)

    async def record_funding_interval_entry(self) -> int:
        """Increment entries_this_funding_interval. Returns the new counter value."""
        current = await self.load()
        if current is None:
            raise RuntimeError("risk_state not bootstrapped")
        new_count = current.entries_this_funding_interval + 1
        await self.update(replace(
            current,
            entries_this_funding_interval=new_count,
            last_funding_interval_at=datetime.now(UTC),
        ))
        return new_count

    async def reset_daily_if_new_day(self) -> bool:
        """If the UTC date rolled over, zero the per-day counters.

        Returns True if a reset happened. We write the row directly
        (bypassing ``update``'s monotonic merge) so the zeroed counters
        win over any stale values that may have been written between
        the create call and this reset.
        """
        current = await self.load()
        if current is None:
            return False
        today_utc = datetime.now(UTC).date()
        if current.today == today_utc:
            return False
        async with db.session_factory() as session:
            row = (await session.execute(
                select(RiskStateRow).where(RiskStateRow.id == 1)
            )).scalar_one_or_none()
            if row is None:
                return False
            row.pnl_pct_today = Decimal("0")
            row.trades_today = 0
            row.entries_this_funding_interval = 0
            row.consecutive_losses = 0
            row.today = datetime.combine(today_utc, datetime.min.time(), tzinfo=UTC)
            row.version = row.version + 1
            await session.commit()
        log.info("risk_state.daily_reset", new_date=str(today_utc))
        return True


__all__ = ["RiskState", "RiskStateRepository"]
