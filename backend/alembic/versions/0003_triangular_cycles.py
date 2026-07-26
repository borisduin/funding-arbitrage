"""triangular_cycles table (Fase 9.3)

Revision ID: 0003
Revises: 0002
Create Date: 2026-07-19
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "triangular_cycles",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tag", sa.String(length=8), nullable=False),
        sa.Column("venue", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="new"),
        # JSONB on Postgres, JSON on SQLite. Alembic uses sa.JSON which
        # SQLAlchemy translates to JSONB on Postgres when alembic_version
        # is on a Postgres dialect. 3 leg dicts (see TriangularCycleLeg).
        sa.Column("legs", sa.JSON(), nullable=False),
        sa.Column("total_quantity", sa.Numeric(precision=38, scale=18), nullable=False, server_default="0"),
        sa.Column("realized_pnl_usdt", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unwound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.String(length=512), nullable=True),
        sa.Column("is_paper", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tag", name="uq_tri_cycle_tag"),
    )
    op.create_index("ix_triangular_cycles_tag", "triangular_cycles", ["tag"])
    op.create_index("ix_tri_cycle_venue_status", "triangular_cycles", ["venue", "status"])
    op.create_index("ix_tri_cycle_status_filled_at", "triangular_cycles", ["status", "filled_at"])


def downgrade() -> None:
    op.drop_index("ix_tri_cycle_status_filled_at", table_name="triangular_cycles")
    op.drop_index("ix_tri_cycle_venue_status", table_name="triangular_cycles")
    op.drop_index("ix_triangular_cycles_tag", table_name="triangular_cycles")
    op.drop_table("triangular_cycles")
