"""pricing_rules.volume_tiers: bulk volume-discount ladder

Revision ID: b3d5f7a9c1e4
Revises: a1c3e5b7d9f2
Create Date: 2026-12-03 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b3d5f7a9c1e4'
down_revision: Union[str, None] = 'a1c3e5b7d9f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('pricing_rules', sa.Column('volume_tiers', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('pricing_rules', 'volume_tiers')
