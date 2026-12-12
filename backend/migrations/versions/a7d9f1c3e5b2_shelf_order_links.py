"""shelf order links: order_lines.stock_item_id, stock_items.avg_cost_per_unit

Revision ID: a7d9f1c3e5b2
Revises: f2a4c6e8b0d1
Create Date: 2026-12-12 10:00:00.000000

KissanSetu v2 (agent-hub inventory model), PR 3 — additive columns that let an
order line draw from godown shelf stock (``stock_item_id``) and let a shelf item
carry its weighted-average procurement cost (``avg_cost_per_unit``), the COGS
basis relieved from godown_inventory when a shelf sale settles. Both nullable;
legacy farmer-direct order lines keep ``listing_id`` and leave these null.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7d9f1c3e5b2'
down_revision: Union[str, None] = 'f2a4c6e8b0d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('order_lines') as batch:
        batch.add_column(sa.Column('stock_item_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(
            'fk_order_lines_stock_item', 'stock_items', ['stock_item_id'], ['id']
        )
        batch.create_index('ix_order_lines_stock_item_id', ['stock_item_id'])

    op.add_column(
        'stock_items',
        sa.Column('avg_cost_per_unit', sa.Numeric(12, 2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('stock_items', 'avg_cost_per_unit')
    with op.batch_alter_table('order_lines') as batch:
        batch.drop_index('ix_order_lines_stock_item_id')
        batch.drop_constraint('fk_order_lines_stock_item', type_='foreignkey')
        batch.drop_column('stock_item_id')
