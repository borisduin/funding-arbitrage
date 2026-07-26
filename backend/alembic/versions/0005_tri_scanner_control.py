"""tri_scanner_control table (Fase 8.7 -- manual Run-Now control row)

Revision ID: 0005
Revises: 0004
Create Date: 2026-07-20

Adds a singleton control row that the dashboard pokes via
``POST /triangular/run-now``. The triangular daemon polls
``run_now_requested_at`` once per loop iteration and triggers an
extra ``scan_tri_once(stream)`` when the timestamp has been bumped
past the last-processed one.

One row only: enforced by the integer primary key with default=1 plus
the bootstrap helper that ensures it exists at app startup.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "tri_scanner_control",
        sa.Column(
            "id",
            sa.Integer(),
            primary_key=True,
            nullable=False,
            server_default="1",
        ),
        sa.Column("run_now_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_iteration_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_iteration_status",
            sa.String(length=32),
            nullable=False,
            server_default="never",
        ),
        sa.Column(
            "iteration_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "triangles_published_total",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "last_triangles_published",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.CheckConstraint("id = 1", name="ck_tri_scanner_control_singleton"),
    )
    op.create_index(
        "ix_tri_scanner_control_run_now",
        "tri_scanner_control",
        ["run_now_requested_at"],
    )

    # Seed the singleton row. ``id=1`` is the canonical row; the
    # bootstrap helper writes the same row on app startup if not
    # present, but we seed it here too so the very first request to
    # /triangular/scanner-status always succeeds.
    op.execute(
        sa.text(
            "INSERT INTO tri_scanner_control (id, last_iteration_status, iteration_count, "
            "triangles_published_total, last_triangles_published) "
            "VALUES (1, 'never', 0, 0, 0) "
            "ON CONFLICT (id) DO NOTHING"
        )
    )


def downgrade() -> None:
    op.drop_index(
        "ix_tri_scanner_control_run_now", table_name="tri_scanner_control"
    )
    op.drop_table("tri_scanner_control")
