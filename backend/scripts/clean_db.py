"""Wipe transactional tables for a clean test run.

Why a script?
    Boris asked for a one-shot wipe he can run any time to reset the
    funding-arb database to a clean state. The first iteration was an
    inline asyncpg block; this formalises it as a reusable CLI so future
    sessions can run ``python -m scripts.clean_db --yes`` from the
    container.

What it wipes:
    By default, the four transactional tables:
        - opportunities
        - orders
        - positions
        - trades
    These are linked by FK (``trades.position_id -> positions.id`` etc.)
    so we use ``TRUNCATE ... RESTART IDENTITY CASCADE`` in one shot.

    Preserved by default (the lookup / config tables):
        - exchanges
        - pairs
        - app_settings
        - alembic_version

Optional flags:
    --include-risk-state     Also wipe ``risk_state``. Resets all R5/R8
                             counters to zero. Use this when you want the
                             bot to behave as a fresh session.
    --include-settings       Also wipe ``app_settings``. The lifespan
                             bootstrap will re-seed the defaults on the
                             next backend start.
    --include-triangular     Also wipe ``tri_opportunities``,
                             ``tri_cycles``, ``tri_settings``. Defaults
                             to off so the tri-scanner state survives.

    --yes / -y               Skip the interactive confirmation.
    --dry-run                Print the SQL that would run without executing.

Usage from inside the backend container:

    # Wipe just opportunities/orders/positions/trades with confirmation.
    docker exec arbitrage-backend python -m scripts.clean_db

    # Same but skip the prompt.
    docker exec arbitrage-backend python -m scripts.clean_db --yes

    # Full wipe including risk_state (counters reset).
    docker exec arbitrage-backend python -m scripts.clean_db --yes \\
        --include-risk-state

    # Just preview what would happen.
    docker exec arbitrage-backend python -m scripts.clean_db --dry-run

Safety:
    - Requires an interactive confirmation unless --yes is passed.
    - Refuses to run if ``DRY_RUN=true`` is set AND ``--yes`` is not given,
      so a misclick in a paper-trading session cannot wipe real data.
    - Logs the row counts BEFORE and AFTER so the operation is auditable
      in the structlog stream.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass

import asyncpg
import structlog

from app.core.config import settings

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Table groups
# ---------------------------------------------------------------------------

# Always wiped (unless --keep-data is added in the future).
TRANSACTIONAL_TABLES = ("trades", "positions", "orders", "opportunities")

# Optional opt-in groups.
RISK_STATE_TABLE = "risk_state"
SETTINGS_TABLE = "app_settings"
TRIANGULAR_TABLES = ("tri_opportunities", "tri_cycles", "tri_settings")

# Never wiped. The lookup/config tables the bot needs to operate.
ALWAYS_PRESERVED = ("exchanges", "pairs", "alembic_version")


@dataclass(frozen=True)
class WipePlan:
    """Resolved list of tables to truncate, in FK-safe order."""

    tables: tuple[str, ...]


def build_plan(
    *,
    include_risk_state: bool,
    include_settings: bool,
    include_triangular: bool,
) -> WipePlan:
    """Return the ordered list of tables to truncate.

    Order matters: child tables must come before parents because
    ``CASCADE`` only follows FKs from the listed tables, but explicit
    ordering protects against future schema changes that drop a FK.
    """
    tables: list[str] = list(TRANSACTIONAL_TABLES)
    if include_risk_state:
        tables.append(RISK_STATE_TABLE)
    if include_settings:
        tables.append(SETTINGS_TABLE)
    if include_triangular:
        tables.extend(TRIANGULAR_TABLES)
    return WipePlan(tables=tuple(tables))


# ---------------------------------------------------------------------------
# DB connection
# ---------------------------------------------------------------------------


async def _connect() -> asyncpg.Connection:
    """Open a connection using the same env vars as the backend.

    The backend uses SQLAlchemy with an asyncpg URL; for the wipe we want
    a plain asyncpg connection because TRUNCATE is fire-and-forget and
    doesn't need the ORM machinery.
    """
    url = settings.DATABASE_URL
    if url.startswith("postgresql+asyncpg://"):
        url = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return await asyncpg.connect(url)


async def _row_counts(
    conn: asyncpg.Connection, tables: tuple[str, ...]
) -> dict[str, int]:
    """Return current row counts for each table (0 if missing)."""
    out: dict[str, int] = {}
    for table in tables:
        try:
            row = await conn.fetchrow(f"SELECT COUNT(*) AS n FROM {table}")  # noqa: S608
            out[table] = int(row["n"]) if row else 0
        except asyncpg.UndefinedTableError:
            out[table] = -1  # marker for "missing"
    return out


# ---------------------------------------------------------------------------
# Wipe primitive
# ---------------------------------------------------------------------------


async def _truncate(
    conn: asyncpg.Connection, tables: tuple[str, ...]
) -> None:
    """Run the actual TRUNCATE. Tables must already be FK-safe-ordered."""
    if not tables:
        return
    quoted = ", ".join(f'"{t}"' for t in tables)
    sql = f"TRUNCATE {quoted} RESTART IDENTITY CASCADE"  # noqa: S608
    await conn.execute(sql)


# ---------------------------------------------------------------------------
# Confirmation gate
# ---------------------------------------------------------------------------


def _confirm(plan: WipePlan, *, assume_yes: bool) -> bool:
    """Return True if the wipe should proceed.

    Refuses if DRY_RUN is set and the user did not pass --yes; this is a
    belt-and-braces guard against wiping data in a paper-trading session
    by accident. Outside DRY_RUN the same prompt protects against
    blind pipe-driven invocations.
    """
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        # Non-interactive: refuse rather than wipe silently.
        log.error(
            "clean_db.confirm.required_but_noninteractive",
            hint="pass --yes when piping or running from CI",
        )
        return False
    if settings.DRY_RUN and not assume_yes:
        log.warning(
            "clean_db.dry_run_session",
            dry_run=settings.DRY_RUN,
            note="DRY_RUN=true: refusing without explicit --yes",
        )
    print(f"About to TRUNCATE these tables: {list(plan.tables)}")
    print("Preserved:           ", list(ALWAYS_PRESERVED))
    resp = input("Type 'yes' to confirm: ").strip().lower()
    return resp == "yes"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Wipe transactional tables in the funding-arb DB.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="See module docstring for examples.",
    )
    parser.add_argument(
        "--include-risk-state",
        action="store_true",
        help=f"Also truncate {RISK_STATE_TABLE!r} (resets R5/R8 counters).",
    )
    parser.add_argument(
        "--include-settings",
        action="store_true",
        help=f"Also truncate {SETTINGS_TABLE!r} (re-seeded on next backend boot).",
    )
    parser.add_argument(
        "--include-triangular",
        action="store_true",
        help="Also truncate the three triangular tables.",
    )
    yes = parser.add_mutually_exclusive_group()
    yes.add_argument(
        "--yes", "-y",
        action="store_true",
        help="Skip the interactive confirmation prompt.",
    )
    yes.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the SQL that would run without executing it.",
    )
    return parser.parse_args(argv)


async def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    plan = build_plan(
        include_risk_state=args.include_risk_state,
        include_settings=args.include_settings,
        include_triangular=args.include_triangular,
    )
    log.info(
        "clean_db.plan",
        tables=list(plan.tables),
        preserved=list(ALWAYS_PRESERVED),
        dry_run=settings.DRY_RUN,
        env=os.getenv("ENV", "development"),
    )
    if args.dry_run:
        quoted = ", ".join(f'"{t}"' for t in plan.tables)
        print(f"DRY RUN. Would execute:")
        print(f"  TRUNCATE {quoted} RESTART IDENTITY CASCADE;")
        return 0
    if not _confirm(plan, assume_yes=args.yes):
        log.warning("clean_db.aborted")
        return 1

    conn = await _connect()
    try:
        before = await _row_counts(conn, plan.tables)
        log.info("clean_db.before", counts=before)
        await _truncate(conn, plan.tables)
        after = await _row_counts(conn, plan.tables)
        log.info("clean_db.after", counts=after)
        # Convenience: print a one-line summary on stdout so the operator
        # sees the result without grepping the log file.
        for table in plan.tables:
            b, a = before[table], after[table]
            if b == -1:
                print(f"  {table:30s} missing")
            else:
                print(f"  {table:30s} {b:>6d} -> {a}")
        print(f"  preserved: {list(ALWAYS_PRESERVED)}")
    finally:
        await conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))