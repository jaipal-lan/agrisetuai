"""recon_exceptions: payment/settlement reconciliation exception queue

Revision ID: a1c3e5b7d9f2
Revises: f4a6b8c0d2e5
Create Date: 2026-12-03 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1c3e5b7d9f2'
down_revision: Union[str, None] = 'f4a6b8c0d2e5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'recon_exceptions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('dedupe_key', sa.String(length=120), nullable=False),
        sa.Column('kind', sa.String(length=40), nullable=False),
        sa.Column('severity', sa.String(length=12), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=True),
        sa.Column('reference', sa.String(length=120), nullable=True),
        sa.Column('detail', sa.Text(), nullable=False),
        sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('run_id', sa.String(length=24), nullable=True),
        sa.Column('resolved_by', sa.Integer(), nullable=True),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolution_note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id']),
        sa.ForeignKeyConstraint(['resolved_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dedupe_key'),
    )
    op.create_index(op.f('ix_recon_exceptions_dedupe_key'),
                    'recon_exceptions', ['dedupe_key'], unique=True)
    op.create_index(op.f('ix_recon_exceptions_kind'),
                    'recon_exceptions', ['kind'], unique=False)
    op.create_index(op.f('ix_recon_exceptions_order_id'),
                    'recon_exceptions', ['order_id'], unique=False)
    op.create_index(op.f('ix_recon_exceptions_status'),
                    'recon_exceptions', ['status'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_recon_exceptions_status'), table_name='recon_exceptions')
    op.drop_index(op.f('ix_recon_exceptions_order_id'), table_name='recon_exceptions')
    op.drop_index(op.f('ix_recon_exceptions_kind'), table_name='recon_exceptions')
    op.drop_index(op.f('ix_recon_exceptions_dedupe_key'), table_name='recon_exceptions')
    op.drop_table('recon_exceptions')
