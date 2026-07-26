"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-07-16

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "exchanges",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("ccxt_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("ccxt_id", name="uq_exchange_ccxt_id"),
    )
    op.create_index("ix_exchanges_ccxt_id", "exchanges", ["ccxt_id"])

    op.create_table(
        "pairs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("exchange_id", sa.String(length=36), sa.ForeignKey("exchanges.id"), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("base", sa.String(length=16), nullable=False),
        sa.Column("quote", sa.String(length=16), nullable=False),
        sa.Column("contract_size", sa.Numeric(precision=38, scale=18), nullable=False, server_default="1"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("exchange_id", "symbol", name="uq_pair_exchange_symbol"),
    )
    op.create_index("ix_pairs_symbol", "pairs", ["symbol"])
    op.create_index("ix_pair_base_quote", "pairs", ["base", "quote"])

    op.create_table(
        "opportunities",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("asset", sa.String(length=32), nullable=False),
        sa.Column("long_venue", sa.String(length=64), nullable=False),
        sa.Column("short_venue", sa.String(length=64), nullable=False),
        sa.Column("long_symbol", sa.String(length=64), nullable=False),
        sa.Column("short_symbol", sa.String(length=64), nullable=False),
        sa.Column("long_funding_rate", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("short_funding_rate", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("spread_pct", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("net_apr_pct", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("min_volume_usd", sa.Numeric(precision=20, scale=2), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="new"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("notes", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_opportunities_asset", "opportunities", ["asset"])
    op.create_index("ix_opp_status_created", "opportunities", ["status", "created_at"])
    op.create_index("ix_opp_long_venue_short_venue", "opportunities", ["long_venue", "short_venue"])

    op.create_table(
        "orders",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("opportunity_id", sa.String(length=36), sa.ForeignKey("opportunities.id"), nullable=True),
        sa.Column("exchange_id", sa.String(length=36), sa.ForeignKey("exchanges.id"), nullable=False),
        sa.Column("pair_id", sa.String(length=36), sa.ForeignKey("pairs.id"), nullable=False),
        sa.Column("client_order_id", sa.String(length=64), nullable=False),
        sa.Column("exchange_order_id", sa.String(length=128), nullable=True),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("type", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("quantity", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("price", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("filled_quantity", sa.Numeric(precision=38, scale=18), nullable=False, server_default="0"),
        sa.Column("avg_fill_price", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("fee_paid", sa.Numeric(precision=38, scale=18), nullable=False, server_default="0"),
        sa.Column("is_paper", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("error_message", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("client_order_id", name="uq_order_client_order_id"),
    )
    op.create_index("ix_orders_client_order_id", "orders", ["client_order_id"])
    op.create_index("ix_order_status_exchange", "orders", ["status", "exchange_id"])

    op.create_table(
        "positions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("opportunity_id", sa.String(length=36), sa.ForeignKey("opportunities.id"), nullable=False),
        sa.Column("long_order_id", sa.String(length=36), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("short_order_id", sa.String(length=36), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("asset", sa.String(length=32), nullable=False),
        sa.Column("long_venue", sa.String(length=64), nullable=False),
        sa.Column("short_venue", sa.String(length=64), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("entry_price_long", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("entry_price_short", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("current_price", sa.Numeric(precision=38, scale=18), nullable=True),
        sa.Column("funding_collected", sa.Numeric(precision=38, scale=18), nullable=False, server_default="0"),
        sa.Column("realized_pnl", sa.Numeric(precision=38, scale=18), nullable=False, server_default="0"),
        sa.Column("unrealized_pnl", sa.Numeric(precision=38, scale=18), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("opportunity_id", name="uq_position_opportunity"),
    )
    op.create_index("ix_position_status_opened", "positions", ["status", "opened_at"])

    op.create_table(
        "trades",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("position_id", sa.String(length=36), sa.ForeignKey("positions.id"), nullable=False),
        sa.Column("asset", sa.String(length=32), nullable=False),
        sa.Column("long_venue", sa.String(length=64), nullable=False),
        sa.Column("short_venue", sa.String(length=64), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("entry_spread_pct", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("exit_spread_pct", sa.Numeric(precision=20, scale=10), nullable=True),
        sa.Column("funding_collected", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("realized_pnl", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("fees_paid", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("hold_duration_hours", sa.Numeric(precision=20, scale=4), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("is_paper", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("close_reason", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_trade_closed_at", "trades", ["closed_at"])
    op.create_index("ix_trade_asset_closed", "trades", ["asset", "closed_at"])


def downgrade() -> None:
    op.drop_table("trades")
    op.drop_table("positions")
    op.drop_table("orders")
    op.drop_table("opportunities")
    op.drop_table("pairs")
    op.drop_table("exchanges")
