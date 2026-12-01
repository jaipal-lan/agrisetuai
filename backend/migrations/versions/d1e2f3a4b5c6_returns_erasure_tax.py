"""return-requests table, commodity HSN + return policy, user erasure fields

Adds:
- commodities.hsn_code, commodities.return_policy (reverse-logistics + GST HSN)
- users.deletion_requested_at, users.deleted_at (DPDP self-service erasure)
- return_requests table (reverse pickup on a verified defect for staples)

Revision ID: d1e2f3a4b5c6
Revises: b2d4f6a8c0e1
Create Date: 2026-11-25 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'd1e2f3a4b5c6'
down_revision: Union[str, None] = 'b2d4f6a8c0e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('commodities', schema=None) as batch_op:
        batch_op.add_column(sa.Column('hsn_code', sa.String(length=12), nullable=True))
        batch_op.add_column(sa.Column('return_policy', sa.String(length=16), nullable=True))

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('deletion_requested_at', sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column('deleted_at', sa.String(length=40), nullable=True))

    with op.batch_alter_table('reviews', schema=None) as batch_op:
        batch_op.add_column(sa.Column('hidden', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('moderation_note', sa.String(length=300), nullable=True))
        batch_op.add_column(sa.Column('moderated_by', sa.Integer(), nullable=True))
        batch_op.create_index('ix_reviews_hidden', ['hidden'], unique=False)

    op.create_table(
        'return_requests',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=False),
        sa.Column('dispute_id', sa.Integer(), nullable=True),
        sa.Column('buyer_id', sa.Integer(), nullable=False),
        sa.Column('reason_code', sa.String(length=40), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='requested'),
        sa.Column('pickup_address', sa.JSON(), nullable=True),
        sa.Column('carrier_id', sa.Integer(), nullable=True),
        sa.Column('evidence', sa.JSON(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('picked_up_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id']),
        sa.ForeignKeyConstraint(['dispute_id'], ['disputes.id']),
        sa.ForeignKeyConstraint(['buyer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['carrier_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_return_requests_order_id', 'return_requests', ['order_id'], unique=False)
    op.create_index('ix_return_requests_buyer_id', 'return_requests', ['buyer_id'], unique=False)
    op.create_index('ix_return_requests_status', 'return_requests', ['status'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_return_requests_status', table_name='return_requests')
    op.drop_index('ix_return_requests_buyer_id', table_name='return_requests')
    op.drop_index('ix_return_requests_order_id', table_name='return_requests')
    op.drop_table('return_requests')

    with op.batch_alter_table('reviews', schema=None) as batch_op:
        batch_op.drop_index('ix_reviews_hidden')
        batch_op.drop_column('moderated_by')
        batch_op.drop_column('moderation_note')
        batch_op.drop_column('hidden')

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('deleted_at')
        batch_op.drop_column('deletion_requested_at')

    with op.batch_alter_table('commodities', schema=None) as batch_op:
        batch_op.drop_column('return_policy')
        batch_op.drop_column('hsn_code')
