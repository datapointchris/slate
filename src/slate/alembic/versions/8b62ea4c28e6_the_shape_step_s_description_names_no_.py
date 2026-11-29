"""the shape step's description names no time budget

Revision ID: 8b62ea4c28e6
Revises: 7a7a0e314de0
Create Date: 2026-11-29 14:36:51.195632

A pitch carries no time budget, because one guessed before the design has no basis. The shape
step's row says what a pitch does carry. The downgrade leaves the row as the upgrade wrote it.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '8b62ea4c28e6'
down_revision = '7a7a0e314de0'
branch_labels = None
depends_on = None

worklog_steps = sa.table('worklog_steps', sa.column('name', sa.Text), sa.column('description', sa.Text))


def upgrade() -> None:
    op.execute(
        worklog_steps.update()
        .where(worklog_steps.c.name == 'shape')
        .values(
            description="Talk an idea through and write the initiative's pitch: the problem, why now, what is out, and the rabbit holes"
        )
    )


def downgrade() -> None:
    pass
