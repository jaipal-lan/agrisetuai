"""recurring_orders table (standing/scheduled reorders)

Revision ID: d7f9b1a3c5e8
Revises: c5e7a9b1d3f6
Create Date: 2026-12-04 12:00:00.000000

Chains off c5e7a9b1d3f6 (the credit-terms migration, merged first) to keep a
single linear Alembic head.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7f9b1a3c5e8'
down_revision: Union[str, None] = 'c5e7a9b1d3f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'recurring_orders',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('buyer_id', sa.Integer(), nullable=False),
        sa.Column('source_order_id', sa.Integer(), nullable=False),
        sa.Column('commodity_id', sa.Integer(), nullable=True),
        sa.Column('quantity', sa.Numeric(14, 3), nullable=True),
        sa.Column('interval_days', sa.Integer(), nullable=False, server_default='14'),
        sa.Column('status', sa.String(length=12), nullable=False, server_default='active'),
        sa.Column('next_run_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_result', sa.String(length=200), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['buyer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['source_order_id'], ['orders.id']),
        sa.ForeignKeyConstraint(['commodity_id'], ['commodities.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_recurring_orders_buyer_id', 'recurring_orders', ['buyer_id'])
    op.create_index('ix_recurring_orders_source_order_id', 'recurring_orders', ['source_order_id'])
    op.create_index('ix_recurring_orders_status', 'recurring_orders', ['status'])
    op.create_index('ix_recurring_orders_next_run_at', 'recurring_orders', ['next_run_at'])


def downgrade() -> None:
    op.drop_index('ix_recurring_orders_next_run_at', table_name='recurring_orders')
    op.drop_index('ix_recurring_orders_status', table_name='recurring_orders')
    op.drop_index('ix_recurring_orders_source_order_id', table_name='recurring_orders')
    op.drop_index('ix_recurring_orders_buyer_id', table_name='recurring_orders')
    op.drop_table('recurring_orders')
