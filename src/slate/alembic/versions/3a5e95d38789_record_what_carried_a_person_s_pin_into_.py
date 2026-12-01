"""record what carried a person's pin into a filing

Revision ID: 3a5e95d38789
Revises: ffc4e9399602
Create Date: 2026-12-01 17:13:12.578510

`records.pinned_via` is the ref of what carried a person's pin into a service's filing, such as a
capture the person marked now. It is null on every pin a person set through the pin route.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '3a5e95d38789'
down_revision = 'ffc4e9399602'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('records', sa.Column('pinned_via', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('records', 'pinned_via')
