"""a review round over an issue is a document kind of its own

Revision ID: a18f0ce6895f
Revises: ed3e10c3aa1e
Create Date: 2026-12-20 10:47:52.029325

fleet's daemon records one review round over an issue's pull requests as the issue's `round-<k>`
document. Kept as a `review`, a check reading an issue's reviews would count a round's record as a
clean review. The release before reads a `review-round` document, since a read carries the kind as
text, and refuses to create one.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'a18f0ce6895f'
down_revision = 'ed3e10c3aa1e'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("INSERT INTO document_kinds (name) VALUES ('review-round')")


def downgrade() -> None:
    op.execute("DELETE FROM document_kinds WHERE name = 'review-round'")
