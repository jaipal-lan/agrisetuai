"""delivery_runs + delivery_run_orders (transport-cost pooling)

Revision ID: e9c1b3d5f7a2
Revises: d7f9b1a3c5e8
Create Date: 2026-12-04 13:00:00.000000

Chains off d7f9b1a3c5e8 (the recurring-orders migration, merged just before this)
to keep a single linear Alembic head.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9c1b3d5f7a2'
down_revision: Union[str, None] = 'd7f9b1a3c5e8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'delivery_runs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('public_id', sa.String(length=24), nullable=False),
        sa.Column('destination_mandal_id', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=12), nullable=False, server_default='open'),
        sa.Column('pooled_trip_cost', sa.Numeric(14, 2), nullable=False, server_default='0'),
        sa.Column('total_billable_kg', sa.Numeric(14, 3), nullable=False, server_default='0'),
        sa.Column('order_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['destination_mandal_id'], ['mandals.id']),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('public_id'),
    )
    op.create_index('ix_delivery_runs_public_id', 'delivery_runs', ['public_id'])
    op.create_index('ix_delivery_runs_destination_mandal_id', 'delivery_runs', ['destination_mandal_id'])
    op.create_index('ix_delivery_runs_status', 'delivery_runs', ['status'])
    op.create_table(
        'delivery_run_orders',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('run_id', sa.Integer(), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=False),
        sa.Column('billable_kg', sa.Numeric(14, 3), nullable=False),
        sa.Column('transport_charge', sa.Numeric(14, 2), nullable=False),
        sa.Column('fair_share', sa.Numeric(14, 2), nullable=False),
        sa.Column('rebate', sa.Numeric(14, 2), nullable=False),
        sa.ForeignKeyConstraint(['run_id'], ['delivery_runs.id']),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('order_id'),
    )
    op.create_index('ix_delivery_run_orders_run_id', 'delivery_run_orders', ['run_id'])
    op.create_index('ix_delivery_run_orders_order_id', 'delivery_run_orders', ['order_id'])


def downgrade() -> None:
    op.drop_index('ix_delivery_run_orders_order_id', table_name='delivery_run_orders')
    op.drop_index('ix_delivery_run_orders_run_id', table_name='delivery_run_orders')
    op.drop_table('delivery_run_orders')
    op.drop_index('ix_delivery_runs_status', table_name='delivery_runs')
    op.drop_index('ix_delivery_runs_destination_mandal_id', table_name='delivery_runs')
    op.drop_index('ix_delivery_runs_public_id', table_name='delivery_runs')
    op.drop_table('delivery_runs')
