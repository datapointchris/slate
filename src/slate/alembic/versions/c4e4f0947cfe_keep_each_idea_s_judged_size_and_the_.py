"""keep each idea's judged size and the description it was judged from

Revision ID: c4e4f0947cfe
Revises: f8a84b313cd4
Create Date: 2026-12-30 23:36:37.312835

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c4e4f0947cfe'
down_revision = 'f8a84b313cd4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('ideas', sa.Column('size_issues', sa.Integer(), nullable=True))
    op.add_column('ideas', sa.Column('size_reason', sa.Text(), nullable=True))
    op.add_column('ideas', sa.Column('sized_description_hash', sa.Text(), nullable=True))
    op.create_check_constraint(op.f('ck_ideas_idea_size_issues_positive'), 'ideas', 'size_issues >= 1')


def downgrade() -> None:
    op.drop_constraint(op.f('ck_ideas_idea_size_issues_positive'), 'ideas', type_='check')
    op.drop_column('ideas', 'sized_description_hash')
    op.drop_column('ideas', 'size_reason')
    op.drop_column('ideas', 'size_issues')
