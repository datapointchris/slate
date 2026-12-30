"""drop upkeep_passes.read_due, which the release before reads no more

Revision ID: e57ae69c542f
Revises: 3a7c5e91d204
Create Date: 2026-12-30 03:20:43.826811

The release before leaves the column out of its mapper, so it neither selects nor inserts it while
this one rolls out. The downgrade adds it back, false on every row.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'e57ae69c542f'
down_revision = '3a7c5e91d204'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column('upkeep_passes', 'read_due')


def downgrade() -> None:
    op.add_column(
        'upkeep_passes', sa.Column('read_due', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False)
    )
