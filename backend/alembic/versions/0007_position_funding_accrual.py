"""live funding accrual columns on positions (Fase 8.9 subphase 11)

Revision ID: 0007
Revises: 0006
Create Date: 2026-07-25

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "positions",
        sa.Column("funding_interval_hours", sa.Numeric(precision=8, scale=4),
                  nullable=True),
    )
    op.add_column(
        "positions",
        sa.Column("last_funding_accrued_at", sa.DateTime(timezone=True),
                  nullable=True),
    )


def downgrade() -> None:
    op.drop_column("positions", "last_funding_accrued_at")
    op.drop_column("positions", "funding_interval_hours")
