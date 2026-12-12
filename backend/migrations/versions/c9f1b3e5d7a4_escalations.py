"""escalations: app-wide escalation matrix

Revision ID: c9f1b3e5d7a4
Revises: b8e0a2d4f6c3
Create Date: 2026-12-12 14:00:00.000000

KissanSetu v2 (agent-hub inventory model), PR 8 — the app-wide escalation
matrix. Purely additive: a generic escalation record routed up a role ladder
with an SLA clock.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c9f1b3e5d7a4'
down_revision: Union[str, None] = 'b8e0a2d4f6c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'escalations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('public_id', sa.String(length=24), nullable=False),
        sa.Column('object_type', sa.String(length=32), nullable=False),
        sa.Column('object_id', sa.String(length=40), nullable=False),
        sa.Column('category', sa.String(length=40), nullable=False, server_default='other'),
        sa.Column('subject', sa.Text(), nullable=True),
        sa.Column('opened_by', sa.Integer(), nullable=True),
        sa.Column('level', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('assignee_role', sa.String(length=24), nullable=False),
        sa.Column('assignee_id', sa.Integer(), nullable=True),
        sa.Column('priority', sa.String(length=12), nullable=False, server_default='normal'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='open'),
        sa.Column('sla_due_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolution', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['opened_by'], ['users.id']),
        sa.ForeignKeyConstraint(['assignee_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('public_id', name='uq_escalations_public_id'),
    )
    op.create_index('ix_escalations_public_id', 'escalations', ['public_id'], unique=True)
    op.create_index('ix_escalations_object_type', 'escalations', ['object_type'])
    op.create_index('ix_escalations_object_id', 'escalations', ['object_id'])
    op.create_index('ix_escalations_opened_by', 'escalations', ['opened_by'])
    op.create_index('ix_escalations_assignee_role', 'escalations', ['assignee_role'])
    op.create_index('ix_escalations_status', 'escalations', ['status'])
    op.create_index('ix_escalations_sla_due_at', 'escalations', ['sla_due_at'])


def downgrade() -> None:
    for ix in ('ix_escalations_sla_due_at', 'ix_escalations_status', 'ix_escalations_assignee_role',
               'ix_escalations_opened_by', 'ix_escalations_object_id', 'ix_escalations_object_type',
               'ix_escalations_public_id'):
        op.drop_index(ix, table_name='escalations')
    op.drop_table('escalations')
