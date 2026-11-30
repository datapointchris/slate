"""a dependency edge holds the dependent's start or only its merge

Revision ID: 8ceedf93e9c4
Revises: 8b62ea4c28e6
Create Date: 2026-11-29 19:57:53.748894

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '8ceedf93e9c4'
down_revision = '8b62ea4c28e6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The default keeps every stored edge a start edge, and an API one release behind writes one.
    op.add_column('issue_dependencies', sa.Column('holds', sa.Text(), server_default='start', nullable=False))
    # Autogenerate does not see check constraints, so this one is written by hand.
    op.create_check_constraint(
        op.f('ck_issue_dependencies_issue_dependency_holds_start_or_merge'), 'issue_dependencies', "holds IN ('start', 'merge')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f('ck_issue_dependencies_issue_dependency_holds_start_or_merge'), 'issue_dependencies', type_='check')
    op.drop_column('issue_dependencies', 'holds')
