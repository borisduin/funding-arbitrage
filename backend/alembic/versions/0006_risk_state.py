"""risk_state table for live RiskManager counters (Fase 8.6.C)

Revision ID: 0006
Revises: 0005
Create Date: 2026-07-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "risk_state",
        sa.Column("id", sa.Integer(), primary_key=True, server_default=sa.text("1")),
        sa.Column("current_equity", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("peak_equity", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("pnl_pct_today", sa.Numeric(precision=20, scale=8),
                  nullable=False, server_default=sa.text("0")),
        sa.Column("trades_today", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("entries_this_funding_interval", sa.Integer(),
                  nullable=False, server_default=sa.text("0")),
        sa.Column("consecutive_losses", sa.Integer(),
                  nullable=False, server_default=sa.text("0")),
        sa.Column("last_funding_interval_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("today", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("id = 1", name="ck_risk_state_singleton"),
    )


def downgrade() -> None:
    op.drop_table("risk_state")
