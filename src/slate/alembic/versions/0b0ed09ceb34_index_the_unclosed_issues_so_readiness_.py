"""index the unclosed issues so readiness reads no closed history

Revision ID: 0b0ed09ceb34
Revises: d2ec1f65d722
Create Date: 2026-12-29 00:34:17.523380

Readiness reads only the unclosed issues and the edges between two of them, but `status NOT IN`
cannot use the btree on `status`, so each read still scanned the whole table. On a local Postgres 16
seeded with 480 unclosed and 100,000 closed issues on 2026-12-29, `EXPLAIN ANALYZE` read 2,112
buffers in a parallel seq scan to return 480 rows. This partial index holds the unclosed rows alone,
so the same read is an index scan of 480 entries. Its predicate repeats `CLOSED_ISSUE_STATUSES`, and
Postgres uses it only where a query's predicate names those statuses.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0b0ed09ceb34'
down_revision = 'd2ec1f65d722'
branch_labels = None
depends_on = None

UNCLOSED = sa.text("status NOT IN ('completed', 'canceled')")


def upgrade() -> None:
    op.create_index('idx_issues_unclosed', 'issues', ['id'], unique=False, postgresql_where=UNCLOSED)


def downgrade() -> None:
    op.drop_index('idx_issues_unclosed', table_name='issues', postgresql_where=UNCLOSED)
