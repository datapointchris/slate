"""drop issues.repo and issues.paths, and the worklog's estimated token columns

Revision ID: 657a67634477
Revises: a18f0ce6895f
Create Date: 2026-12-20 21:20:45.051001

The release before keeps each issue's footprint in `footprint_members`, and leaves `issues.repo`,
`issues.paths` and the worklog's four `estimated_*_tokens` columns out of its mappers. Its two
trigger functions mirrored the issue columns with the first declared member for the release before
it, which no running client is any more. Every value they hold is already a member row, and no
write sets a worklog's estimate. So the triggers go first, then their functions, then the columns.

The downgrade adds every column back, fills the issue columns from the first declared member, and
creates release 1's triggers again from its own revision, so a downgrade past it finds them.
"""

import sqlalchemy as sa
from alembic import context
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '657a67634477'
down_revision = 'a18f0ce6895f'
branch_labels = None
depends_on = None

# The revision that wrote the triggers and their functions.
MIRRORING_REVISION = 'ed3e10c3aa1e'
TRIGGERS_ON_TABLES = (
    ('footprint_members_follow_issue_inserts', 'issues'),
    ('footprint_members_follow_issue_updates', 'issues'),
    ('issue_columns_follow_footprint_members', 'footprint_members'),
)
FUNCTIONS = ('footprint_members_follow_issue_columns', 'issue_columns_follow_footprint_members')
ESTIMATED_KINDS = ('uncached_input', 'cache_write', 'cache_read', 'output')

FILL_FROM_FIRST_DECLARED = """
UPDATE issues SET repo = first.repo, paths = first.paths
FROM (
    SELECT DISTINCT ON (issue_id) issue_id, repo, paths FROM footprint_members
    WHERE joined_by = 'declared' ORDER BY issue_id, position, repo
) AS first
WHERE issues.id = first.issue_id
"""
MIRRORED_COLUMNS_OUT_OF_THE_TRAIL = """
UPDATE audit_trail_tables SET ignored_columns = ARRAY(SELECT DISTINCT unnest(ignored_columns || ARRAY['paths', 'repo']) ORDER BY 1)
WHERE table_schema = 'public' AND table_name = 'issues'
"""


def upgrade() -> None:
    for trigger, table in TRIGGERS_ON_TABLES:
        op.execute(f'DROP TRIGGER {trigger} ON {table}')
    for function in FUNCTIONS:
        op.execute(f'DROP FUNCTION {function}()')
    op.drop_index(op.f('ix_issues_repo'), table_name='issues')
    op.drop_column('issues', 'paths')
    op.drop_column('issues', 'repo')
    op.drop_constraint(op.f('ck_worklogs_estimated_tokens_are_not_negative'), 'worklogs', type_='check')
    for kind in ESTIMATED_KINDS:
        op.drop_column('worklogs', f'estimated_{kind}_tokens')


def downgrade() -> None:
    for kind in ESTIMATED_KINDS:
        op.add_column('worklogs', sa.Column(f'estimated_{kind}_tokens', sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        op.f('ck_worklogs_estimated_tokens_are_not_negative'),
        'worklogs',
        ' AND '.join(f'estimated_{kind}_tokens >= 0' for kind in ESTIMATED_KINDS),
    )
    op.add_column('issues', sa.Column('repo', sa.Text(), nullable=True))
    op.add_column('issues', sa.Column('paths', postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False))
    op.create_index(op.f('ix_issues_repo'), 'issues', ['repo'], unique=False)
    op.execute(FILL_FROM_FIRST_DECLARED)
    mirroring = context.script.get_revision(MIRRORING_REVISION).module
    op.execute(mirroring.MEMBERS_FOLLOW_COLUMNS)
    op.execute(mirroring.COLUMNS_FOLLOW_MEMBERS)
    for trigger in mirroring.TRIGGERS:
        op.execute(trigger)
    # A run ending below head declares nothing, so the trail leaves the mirrored columns out as release 1 declared.
    op.execute(MIRRORED_COLUMNS_OUT_OF_THE_TRAIL)
    op.execute('SELECT audit_trail_reconcile()')
