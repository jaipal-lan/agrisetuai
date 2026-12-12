"""cart_items: buyer shelf-stock cart

Revision ID: b8e0a2d4f6c3
Revises: a7d9f1c3e5b2
Create Date: 2026-12-12 12:00:00.000000

KissanSetu v2 (agent-hub inventory model), PR 5 — a buyer's multi-hub cart.
Purely additive: one row per (buyer, stock item); checkout splits it into one
shelf order per item.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b8e0a2d4f6c3'
down_revision: Union[str, None] = 'a7d9f1c3e5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'cart_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('buyer_id', sa.Integer(), nullable=False),
        sa.Column('stock_item_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Numeric(14, 3), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['buyer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['stock_item_id'], ['stock_items.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('buyer_id', 'stock_item_id', name='uq_cart_buyer_item'),
    )
    op.create_index('ix_cart_items_buyer_id', 'cart_items', ['buyer_id'])
    op.create_index('ix_cart_items_stock_item_id', 'cart_items', ['stock_item_id'])


def downgrade() -> None:
    op.drop_index('ix_cart_items_stock_item_id', table_name='cart_items')
    op.drop_index('ix_cart_items_buyer_id', table_name='cart_items')
    op.drop_table('cart_items')
