"""drop message_tokens, which no running release writes

Revision ID: f13009c8e6d3
Revises: 3a5e95d38789
Create Date: 2026-12-01 21:09:24.922847

`message_tokens` held each message's tokens from `PUT /sessions/{id}/usage`, and a trigger forwarded
every write into `cost_moments` and `cost_amounts`. Revision 0163b96d906e copied every row into
those two tables, so they hold the whole history, and dropping this table loses no amount. The
release before this one still serves the route, and only that route writes the table. No CLI that
still runs sends to it.

The trigger is dropped first, and dropping a table leaves its trigger's function, so the function
goes by name. Its row in `audit_trail_tables` goes too, because `declare_audit_trail` only upserts
the models' tables and never removes a row.

The downgrade refuses. Recreating the table would leave it empty while `cost_amounts` holds every
amount, and the trigger would then forward nothing back.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'f13009c8e6d3'
down_revision = '3a5e95d38789'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('DROP TRIGGER forward_message_tokens_to_cost_amounts ON message_tokens')
    op.execute('DROP FUNCTION forward_message_tokens_to_cost_amounts()')
    op.drop_index(op.f('idx_message_tokens_session_id'), table_name='message_tokens')
    op.drop_index(op.f('idx_message_tokens_span_id'), table_name='message_tokens')
    op.drop_index(op.f('idx_message_tokens_written_ts'), table_name='message_tokens')
    op.drop_table('message_tokens')
    op.execute("DELETE FROM audit_trail_tables WHERE table_schema = 'public' AND table_name = 'message_tokens'")


def downgrade() -> None:
    raise NotImplementedError(
        'f13009c8e6d3 dropped message_tokens, whose every row cost_amounts already holds; restore from backup to bring the table back'
    )
