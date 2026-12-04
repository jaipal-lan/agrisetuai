"""credit_lines table + payments.due_at (business trade credit)

Revision ID: c5e7a9b1d3f6
Revises: b3d5f7a9c1e4
Create Date: 2026-12-04 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c5e7a9b1d3f6'
down_revision: Union[str, None] = 'b3d5f7a9c1e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('payments', sa.Column('due_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'credit_lines',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('buyer_id', sa.Integer(), nullable=False),
        sa.Column('limit_amount', sa.Numeric(14, 2), nullable=False, server_default='0'),
        sa.Column('net_days', sa.Integer(), nullable=False, server_default='15'),
        sa.Column('status', sa.String(length=12), nullable=False, server_default='active'),
        sa.Column('granted_by', sa.Integer(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['buyer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['granted_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('buyer_id'),
    )
    op.create_index('ix_credit_lines_buyer_id', 'credit_lines', ['buyer_id'])
    op.create_index('ix_credit_lines_status', 'credit_lines', ['status'])


def downgrade() -> None:
    op.drop_index('ix_credit_lines_status', table_name='credit_lines')
    op.drop_index('ix_credit_lines_buyer_id', table_name='credit_lines')
    op.drop_table('credit_lines')
    op.drop_column('payments', 'due_at')
