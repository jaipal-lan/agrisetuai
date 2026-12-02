"""shipment_locations: persisted courier GPS breadcrumb trail

Revision ID: e3f5a7b9c1d4
Revises: d1e2f3a4b5c6
Create Date: 2026-11-30 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e3f5a7b9c1d4'
down_revision: Union[str, None] = 'd1e2f3a4b5c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'shipment_locations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('shipment_id', sa.Integer(), nullable=False),
        sa.Column('lat', sa.Numeric(9, 6), nullable=False),
        sa.Column('lng', sa.Numeric(9, 6), nullable=False),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['shipment_id'], ['shipments.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_shipment_locations_shipment_id'),
                    'shipment_locations', ['shipment_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_shipment_locations_shipment_id'), table_name='shipment_locations')
    op.drop_table('shipment_locations')
