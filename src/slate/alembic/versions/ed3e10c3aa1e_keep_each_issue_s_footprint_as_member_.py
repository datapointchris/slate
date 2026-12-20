"""keep each issue's footprint as member rows, mirrored into issues.repo and issues.paths for the release before

Revision ID: ed3e10c3aa1e
Revises: 18ce6ac09f49
Create Date: 2026-12-19 19:57:32.659989

The release before reads and writes `issues.repo` and `issues.paths`, and this one reads and writes
only `footprint_members`. Two triggers keep them equal while both serve, and after a rollback.
Footprint order is `position`, then `repo`:

- A write to either column names the first declared member. A new repo takes the place of the one
  it replaced, with the new paths, so it stays first. Clearing the repo removes every declared member.
- A write to a declared member sets both columns from the first declared member, or to no repo and
  no paths where none is left.

Each trigger does nothing when another trigger fired it, as `pg_trigger_depth()` reads, so neither
write fires the other back. The triggers come before the copy, so a write by the release before
during the copy reaches the rows. The copy joins each member by `declared` at its issue's
`created_ts`, which is the best moment on record for when its repo was named.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'ed3e10c3aa1e'
down_revision = '18ce6ac09f49'
branch_labels = None
depends_on = None

MEMBERS_FOLLOW_COLUMNS = """
CREATE FUNCTION footprint_members_follow_issue_columns() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    first_position smallint;
BEGIN
    IF pg_trigger_depth() > 1 THEN
        RETURN NULL;
    END IF;
    IF NEW.repo IS NULL THEN
        DELETE FROM footprint_members WHERE issue_id = NEW.id AND joined_by = 'declared';
        RETURN NULL;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.repo IS NOT NULL THEN
        SELECT position INTO first_position FROM footprint_members
        WHERE issue_id = NEW.id AND repo = OLD.repo AND joined_by = 'declared';
        IF OLD.repo IS DISTINCT FROM NEW.repo THEN
            DELETE FROM footprint_members WHERE issue_id = NEW.id AND repo = OLD.repo AND joined_by = 'declared';
        END IF;
    END IF;
    INSERT INTO footprint_members AS member (issue_id, repo, paths, joined_by, joined_ts, position)
    VALUES (NEW.id, NEW.repo, NEW.paths, 'declared', now(), COALESCE(first_position, 0))
    ON CONFLICT (issue_id, repo) DO UPDATE SET paths = EXCLUDED.paths, joined_by = 'declared', position = EXCLUDED.position
    WHERE member.paths IS DISTINCT FROM EXCLUDED.paths OR member.joined_by <> 'declared' OR member.position <> EXCLUDED.position;
    RETURN NULL;
END
$$
"""

COLUMNS_FOLLOW_MEMBERS = """
CREATE FUNCTION issue_columns_follow_footprint_members() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    target uuid;
    declared boolean;
    first_repo text;
    first_paths text[];
BEGIN
    IF pg_trigger_depth() > 1 THEN
        RETURN NULL;
    END IF;
    IF TG_OP = 'DELETE' THEN
        target := OLD.issue_id;
        declared := OLD.joined_by = 'declared';
    ELSIF TG_OP = 'INSERT' THEN
        target := NEW.issue_id;
        declared := NEW.joined_by = 'declared';
    ELSE
        target := NEW.issue_id;
        declared := NEW.joined_by = 'declared' OR OLD.joined_by = 'declared';
    END IF;
    IF NOT declared THEN
        RETURN NULL;
    END IF;
    SELECT repo, paths INTO first_repo, first_paths
    FROM footprint_members
    WHERE issue_id = target AND joined_by = 'declared'
    ORDER BY position, repo
    LIMIT 1;
    UPDATE issues SET repo = first_repo, paths = COALESCE(first_paths, '{}')
    WHERE id = target AND (repo IS DISTINCT FROM first_repo OR paths IS DISTINCT FROM COALESCE(first_paths, '{}'));
    RETURN NULL;
END
$$
"""

TRIGGERS = (
    'CREATE TRIGGER footprint_members_follow_issue_inserts AFTER INSERT ON issues FOR EACH ROW'
    ' WHEN (NEW.repo IS NOT NULL) EXECUTE FUNCTION footprint_members_follow_issue_columns()',
    'CREATE TRIGGER footprint_members_follow_issue_updates AFTER UPDATE OF repo, paths ON issues FOR EACH ROW'
    ' WHEN (OLD.repo IS DISTINCT FROM NEW.repo OR OLD.paths IS DISTINCT FROM NEW.paths)'
    ' EXECUTE FUNCTION footprint_members_follow_issue_columns()',
    'CREATE TRIGGER issue_columns_follow_footprint_members AFTER INSERT OR UPDATE OR DELETE ON footprint_members'
    ' FOR EACH ROW EXECUTE FUNCTION issue_columns_follow_footprint_members()',
)

COPY = """
INSERT INTO footprint_members (issue_id, repo, paths, joined_by, joined_ts)
SELECT id, repo, paths, 'declared', created_ts FROM issues WHERE repo IS NOT NULL
ON CONFLICT (issue_id, repo) DO NOTHING
"""


def upgrade() -> None:
    op.create_table(
        'footprint_members',
        sa.Column('issue_id', sa.Uuid(), nullable=False),
        sa.Column('repo', sa.Text(), nullable=False),
        sa.Column('paths', postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('joined_by', sa.Text(), nullable=False),
        sa.Column('joined_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('position', sa.SmallInteger(), server_default=sa.text('0'), nullable=False),
        sa.ForeignKeyConstraint(['issue_id'], ['issues.id'], name=op.f('fk_footprint_members_issue_id_issues'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('issue_id', 'repo', name=op.f('pk_footprint_members')),
    )
    op.create_index('idx_footprint_members_repo', 'footprint_members', ['repo'], unique=False)
    op.execute(MEMBERS_FOLLOW_COLUMNS)
    op.execute(COLUMNS_FOLLOW_MEMBERS)
    for trigger in TRIGGERS:
        op.execute(trigger)
    op.execute(COPY)


def downgrade() -> None:
    op.execute('DROP TRIGGER footprint_members_follow_issue_inserts ON issues')
    op.execute('DROP TRIGGER footprint_members_follow_issue_updates ON issues')
    op.drop_index('idx_footprint_members_repo', table_name='footprint_members')
    op.drop_table('footprint_members')
    op.execute('DROP FUNCTION footprint_members_follow_issue_columns()')
    op.execute('DROP FUNCTION issue_columns_follow_footprint_members()')
    # A run ending below head declares nothing, so the registry goes back to what the revision before recorded.
    op.execute(
        "UPDATE audit_trail_tables SET ignored_columns = array_remove(array_remove(ignored_columns, 'paths'), 'repo')"
        " WHERE table_schema = 'public' AND table_name = 'issues'"
    )
    op.execute("DELETE FROM audit_trail_tables WHERE table_schema = 'public' AND table_name = 'footprint_members'")
    op.execute('SELECT audit_trail_reconcile()')
