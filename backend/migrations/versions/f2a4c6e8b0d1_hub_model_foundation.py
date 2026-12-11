"""hub model foundation: hubs, hub_agents, stock_items, intakes

Revision ID: f2a4c6e8b0d1
Revises: e9c1b3d5f7a2
Create Date: 2026-12-11 10:00:00.000000

KissanSetu v2 (agent-hub inventory model), PR 1 — purely additive. Creates the
godown/stock/intake tables that stand alongside the legacy farmer-direct
listings/offers/rfqs during migration. Nothing existing is altered or dropped.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f2a4c6e8b0d1'
down_revision: Union[str, None] = 'e9c1b3d5f7a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'hubs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('public_id', sa.String(length=24), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('mandal_id', sa.Integer(), nullable=True),
        sa.Column('address', sa.Text(), nullable=True),
        sa.Column('latitude', sa.Numeric(9, 6), nullable=True),
        sa.Column('longitude', sa.Numeric(9, 6), nullable=True),
        sa.Column('serviceable_radius_km', sa.Numeric(6, 2), nullable=False, server_default='100'),
        sa.Column('lead_agent_id', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='active'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['mandal_id'], ['mandals.id']),
        sa.ForeignKeyConstraint(['lead_agent_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('public_id'),
    )
    op.create_index('ix_hubs_public_id', 'hubs', ['public_id'])
    op.create_index('ix_hubs_mandal_id', 'hubs', ['mandal_id'])
    op.create_index('ix_hubs_status', 'hubs', ['status'])

    op.create_table(
        'hub_agents',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('hub_id', sa.Integer(), nullable=False),
        sa.Column('agent_id', sa.Integer(), nullable=False),
        sa.Column('role', sa.String(length=24), nullable=False, server_default='agent'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['hub_id'], ['hubs.id']),
        sa.ForeignKeyConstraint(['agent_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('hub_id', 'agent_id', name='uq_hub_agent'),
    )
    op.create_index('ix_hub_agents_hub_id', 'hub_agents', ['hub_id'])
    op.create_index('ix_hub_agents_agent_id', 'hub_agents', ['agent_id'])

    op.create_table(
        'stock_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('public_id', sa.String(length=24), nullable=False),
        sa.Column('hub_id', sa.Integer(), nullable=False),
        sa.Column('commodity_id', sa.Integer(), nullable=False),
        sa.Column('variety_id', sa.Integer(), nullable=True),
        sa.Column('grade_spec_id', sa.Integer(), nullable=True),
        sa.Column('quality_grade', sa.String(length=16), nullable=True),
        sa.Column('unit', sa.String(length=8), nullable=False, server_default='kg'),
        sa.Column('total_qty', sa.Numeric(14, 3), nullable=False, server_default='0'),
        sa.Column('reserved_qty', sa.Numeric(14, 3), nullable=False, server_default='0'),
        sa.Column('sold_qty', sa.Numeric(14, 3), nullable=False, server_default='0'),
        sa.Column('min_order_qty', sa.Numeric(14, 3), nullable=False, server_default='0'),
        sa.Column('shelf_price', sa.Numeric(12, 2), nullable=False),
        sa.Column('currency', sa.String(length=8), nullable=False, server_default='INR'),
        sa.Column('negotiable', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='active'),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['hub_id'], ['hubs.id']),
        sa.ForeignKeyConstraint(['commodity_id'], ['commodities.id']),
        sa.ForeignKeyConstraint(['variety_id'], ['varieties.id']),
        sa.ForeignKeyConstraint(['grade_spec_id'], ['grade_specs.id']),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('public_id'),
    )
    op.create_index('ix_stock_items_public_id', 'stock_items', ['public_id'])
    op.create_index('ix_stock_items_hub_id', 'stock_items', ['hub_id'])
    op.create_index('ix_stock_items_commodity_id', 'stock_items', ['commodity_id'])
    op.create_index('ix_stock_items_status', 'stock_items', ['status'])

    op.create_table(
        'intakes',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('public_id', sa.String(length=24), nullable=False),
        sa.Column('hub_id', sa.Integer(), nullable=False),
        sa.Column('farmer_id', sa.Integer(), nullable=False),
        sa.Column('agent_id', sa.Integer(), nullable=False),
        sa.Column('commodity_id', sa.Integer(), nullable=False),
        sa.Column('variety_id', sa.Integer(), nullable=True),
        sa.Column('gross_weight', sa.Numeric(14, 3), nullable=True),
        sa.Column('tare_weight', sa.Numeric(14, 3), nullable=True),
        sa.Column('net_weight', sa.Numeric(14, 3), nullable=False),
        sa.Column('quality_grade', sa.String(length=16), nullable=True),
        sa.Column('moisture_pct', sa.Numeric(5, 2), nullable=True),
        sa.Column('foreign_matter_pct', sa.Numeric(5, 2), nullable=True),
        sa.Column('damaged_pct', sa.Numeric(5, 2), nullable=True),
        sa.Column('photos', sa.JSON(), nullable=True),
        sa.Column('procurement_price_per_kg', sa.Numeric(12, 2), nullable=False),
        sa.Column('procurement_total', sa.Numeric(14, 2), nullable=False),
        sa.Column('currency', sa.String(length=8), nullable=False, server_default='INR'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='received'),
        sa.Column('payable_posted', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('stock_item_id', sa.Integer(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['hub_id'], ['hubs.id']),
        sa.ForeignKeyConstraint(['farmer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['agent_id'], ['users.id']),
        sa.ForeignKeyConstraint(['commodity_id'], ['commodities.id']),
        sa.ForeignKeyConstraint(['variety_id'], ['varieties.id']),
        sa.ForeignKeyConstraint(['stock_item_id'], ['stock_items.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('public_id'),
    )
    op.create_index('ix_intakes_public_id', 'intakes', ['public_id'])
    op.create_index('ix_intakes_hub_id', 'intakes', ['hub_id'])
    op.create_index('ix_intakes_farmer_id', 'intakes', ['farmer_id'])
    op.create_index('ix_intakes_agent_id', 'intakes', ['agent_id'])
    op.create_index('ix_intakes_commodity_id', 'intakes', ['commodity_id'])
    op.create_index('ix_intakes_status', 'intakes', ['status'])
    op.create_index('ix_intakes_stock_item_id', 'intakes', ['stock_item_id'])


def downgrade() -> None:
    op.drop_index('ix_intakes_stock_item_id', table_name='intakes')
    op.drop_index('ix_intakes_status', table_name='intakes')
    op.drop_index('ix_intakes_commodity_id', table_name='intakes')
    op.drop_index('ix_intakes_agent_id', table_name='intakes')
    op.drop_index('ix_intakes_farmer_id', table_name='intakes')
    op.drop_index('ix_intakes_hub_id', table_name='intakes')
    op.drop_index('ix_intakes_public_id', table_name='intakes')
    op.drop_table('intakes')
    op.drop_index('ix_stock_items_status', table_name='stock_items')
    op.drop_index('ix_stock_items_commodity_id', table_name='stock_items')
    op.drop_index('ix_stock_items_hub_id', table_name='stock_items')
    op.drop_index('ix_stock_items_public_id', table_name='stock_items')
    op.drop_table('stock_items')
    op.drop_index('ix_hub_agents_agent_id', table_name='hub_agents')
    op.drop_index('ix_hub_agents_hub_id', table_name='hub_agents')
    op.drop_table('hub_agents')
    op.drop_index('ix_hubs_status', table_name='hubs')
    op.drop_index('ix_hubs_mandal_id', table_name='hubs')
    op.drop_index('ix_hubs_public_id', table_name='hubs')
    op.drop_table('hubs')
