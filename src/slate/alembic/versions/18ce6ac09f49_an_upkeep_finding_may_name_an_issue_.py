"""an upkeep finding may name an issue with no paths or a free issue in no pursuit

Revision ID: 18ce6ac09f49
Revises: 16eaf4a7677b
Create Date: 2026-12-13 20:37:55.455093

The release before never writes either kind, so it runs beside this check unchanged. A downgrade
deletes the findings of both kinds first, because the older check refuses them.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = '18ce6ac09f49'
down_revision = '16eaf4a7677b'
branch_labels = None
depends_on = None

TABLE = 'upkeep_findings'
CHECK = 'ck_upkeep_findings_upkeep_finding_kind_is_known'
BEFORE = ('overlap', 'duplicate', 'missing_edge', 'cluster', 'due')
ADDED = ('missing_paths', 'no_pursuit')


def kinds_in(kinds: tuple[str, ...]) -> str:
    return f'kind IN ({", ".join(repr(kind) for kind in kinds)})'


def upgrade() -> None:
    op.drop_constraint(op.f(CHECK), TABLE, type_='check')
    op.create_check_constraint(op.f(CHECK), TABLE, kinds_in(BEFORE + ADDED))


def downgrade() -> None:
    op.execute(f'DELETE FROM {TABLE} WHERE {kinds_in(ADDED)}')
    op.drop_constraint(op.f(CHECK), TABLE, type_='check')
    op.create_check_constraint(op.f(CHECK), TABLE, kinds_in(BEFORE))
