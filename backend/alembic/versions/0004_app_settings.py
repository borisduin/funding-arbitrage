"""app_settings + app_settings_history tables (Fase 8.7 - configurable settings in DB)

Revision ID: 0004
Revises: 0003
Create Date: 2026-07-20

Design:
- ``app_settings``: key/value store for runtime knobs (triangular
  fee/min-edge/interval, DRY_RUN, risk limits, ...).  ``value_type``
  column drives coercion on read.  ``version`` column powers
  optimistic locking on writes.
- ``app_settings_history``: audit log of every change.  Written in the
  same transaction as the parent update.

The migration does NOT seed defaults -- that's the responsibility of
``app.services.settings_service.bootstrap_defaults`` so prod and test
stay in sync.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column(
            "value_type",
            sa.String(length=16),
            nullable=False,
            server_default="string",
        ),
        sa.Column(
            "category",
            sa.String(length=32),
            nullable=False,
            server_default="system",
        ),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column(
            "is_sensitive",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_by", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_app_settings_category", "app_settings", ["category"])
    op.create_index(
        "ix_app_settings_updated_at", "app_settings", ["updated_at"]
    )

    op.create_table(
        "app_settings_history",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("old_value_json", sa.JSON(), nullable=True),
        sa.Column("new_value_json", sa.JSON(), nullable=False),
        sa.Column(
            "actor",
            sa.String(length=128),
            nullable=False,
            server_default="system",
        ),
        sa.Column("reason", sa.String(length=512), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_app_settings_history_key", "app_settings_history", ["key"]
    )
    op.create_index(
        "ix_app_settings_history_created_at",
        "app_settings_history",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_app_settings_history_created_at", table_name="app_settings_history"
    )
    op.drop_index("ix_app_settings_history_key", table_name="app_settings_history")
    op.drop_table("app_settings_history")

    op.drop_index("ix_app_settings_updated_at", table_name="app_settings")
    op.drop_index("ix_app_settings_category", table_name="app_settings")
    op.drop_table("app_settings")
