"""record each estimate kind's largest single session

Revision ID: 3a7c5e91d204
Revises: 0b0ed09ceb34
Create Date: 2026-12-30 06:40:00.000000

The size gate compares one session's budget with what an issue's nearest completed records spent. A
record's whole life sums every session on its worklogs, review rounds and fixes included, so the
gate read landing rather than size. These columns hold the p10, p50 and p90 of each record's
largest single session, beside the whole-life percentiles. They are null on an estimate written
before them, and on an initiative's summed estimate.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '3a7c5e91d204'
down_revision = '0b0ed09ceb34'
branch_labels = None
depends_on = None

COLUMNS = ('session_p10', 'session_p50', 'session_p90')


def upgrade() -> None:
    for column in COLUMNS:
        op.add_column('record_estimate_kinds', sa.Column(column, sa.Double(), nullable=True))


def downgrade() -> None:
    for column in COLUMNS:
        op.drop_column('record_estimate_kinds', column)
