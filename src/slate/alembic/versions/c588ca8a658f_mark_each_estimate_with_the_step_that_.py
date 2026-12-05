"""mark each estimate with the step that wrote it and the issues it sums

Revision ID: c588ca8a658f
Revises: f13009c8e6d3
Create Date: 2026-12-04 19:57:29.068320

Both columns are nullable. Every row already written predates a step's estimate, and was drawn from
the nearest completed records. The release before this one writes no step and sums no issues, so
its rows read as such.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'c588ca8a658f'
down_revision = 'f13009c8e6d3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('record_estimates', sa.Column('step', sa.Text(), nullable=True))
    op.add_column('record_estimates', sa.Column('summed_issues', postgresql.ARRAY(sa.BigInteger()), nullable=True))
    op.create_foreign_key(op.f('fk_record_estimates_step_worklog_steps'), 'record_estimates', 'worklog_steps', ['step'], ['name'])


def downgrade() -> None:
    op.drop_constraint(op.f('fk_record_estimates_step_worklog_steps'), 'record_estimates', type_='foreignkey')
    op.drop_column('record_estimates', 'summed_issues')
    op.drop_column('record_estimates', 'step')
