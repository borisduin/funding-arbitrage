"""triangular_opportunities table (Fase 8.4)

Revision ID: 0002
Revises: 0001
Create Date: 2026-07-19
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "triangular_opportunities",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("venue", sa.String(length=64), nullable=False),
        sa.Column("leg0_symbol", sa.String(length=64), nullable=False),
        sa.Column("leg1_symbol", sa.String(length=64), nullable=False),
        sa.Column("leg2_symbol", sa.String(length=64), nullable=False),
        sa.Column("edge_bps", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("gross_edge_bps", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("suggested_size_usdt", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="new"),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("notes", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_triangular_opportunities_venue", "triangular_opportunities", ["venue"])
    op.create_index("ix_tri_opp_venue_status", "triangular_opportunities", ["venue", "status"])
    op.create_index("ix_tri_opp_status_detected", "triangular_opportunities", ["status", "detected_at"])


def downgrade() -> None:
    op.drop_index("ix_tri_opp_status_detected", table_name="triangular_opportunities")
    op.drop_index("ix_tri_opp_venue_status", table_name="triangular_opportunities")
    op.drop_index("ix_triangular_opportunities_venue", table_name="triangular_opportunities")
    op.drop_table("triangular_opportunities")
