"""count each session's cost as amounts by kind, per reported moment

Revision ID: 0163b96d906e
Revises: ed648feb00bf
Create Date: 2026-12-01 12:32:54.535425

Each row of `cost_amounts` is one amount a session spent at one reported moment, in one kind, so a
deployment counts cost in the kinds its weights declare. Every `message_tokens` row is copied into
four rows, one per token kind. The release before this one, and every CLI installed before it,
still write `message_tokens` through `PUT /sessions/{id}/usage`. So a trigger forwards each insert,
update and delete there into `cost_amounts` until `message_tokens` is dropped.

The trigger is created before the copy. `CREATE TRIGGER` holds writes to `message_tokens` until
this transaction commits, so no write lands between the copy and the trigger. The foreign keys,
the primary key and the indexes are added after the copy. Checked row by row, the two foreign keys
took 55 seconds over production's 411,044 messages, and added after the copy the whole upgrade
took about 6.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0163b96d906e'
down_revision = 'ed648feb00bf'
branch_labels = None
depends_on = None

TOKEN_KINDS = """
(VALUES ('uncached_input', {row}.uncached_input_tokens), ('cache_write', {row}.cache_write_tokens),
        ('cache_read', {row}.cache_read_tokens), ('output', {row}.output_tokens)) AS kinds (kind, amount)
"""

FORWARD_MESSAGE_TOKENS = f"""
CREATE FUNCTION forward_message_tokens_to_cost_amounts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        DELETE FROM cost_amounts
        WHERE key = OLD.key AND session_id = OLD.session_id AND kind IN ('uncached_input', 'cache_write', 'cache_read', 'output');
        RETURN OLD;
    END IF;
    INSERT INTO cost_amounts AS held (key, kind, session_id, spent_ts, model, subagent, amount, span_id)
    SELECT NEW.key, kinds.kind, NEW.session_id, NEW.written_ts, NEW.model, NEW.subagent, kinds.amount, NEW.span_id
    FROM {TOKEN_KINDS.format(row='NEW')}
    WHERE NOT EXISTS (SELECT FROM cost_amounts WHERE key = NEW.key AND session_id <> NEW.session_id)
    ON CONFLICT (key, kind) DO UPDATE SET
        spent_ts = EXCLUDED.spent_ts, model = EXCLUDED.model, subagent = EXCLUDED.subagent, span_id = EXCLUDED.span_id,
        amount = GREATEST(held.amount, EXCLUDED.amount)
    WHERE held.session_id = EXCLUDED.session_id;
    RETURN NEW;
END $$;

CREATE TRIGGER forward_message_tokens_to_cost_amounts AFTER INSERT OR UPDATE OR DELETE ON message_tokens
    FOR EACH ROW EXECUTE FUNCTION forward_message_tokens_to_cost_amounts();
"""

COPY_MESSAGE_TOKENS = f"""
INSERT INTO cost_amounts (key, kind, session_id, spent_ts, model, subagent, amount, span_id)
SELECT message.key, kinds.kind, message.session_id, message.written_ts, message.model, message.subagent, kinds.amount, message.span_id
FROM message_tokens AS message CROSS JOIN LATERAL {TOKEN_KINDS.format(row='message')}
"""


def upgrade() -> None:
    op.create_table(
        'cost_amounts',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('spent_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('model', sa.Text(), nullable=True),
        sa.Column('subagent', sa.Text(), nullable=True),
        sa.Column('amount', sa.Double(), nullable=False),
        sa.Column('span_id', sa.BigInteger(), nullable=True),
        sa.CheckConstraint('amount >= 0', name=op.f('ck_cost_amounts_amount_is_not_negative')),
        info={'record_changes': False},
    )
    op.execute(FORWARD_MESSAGE_TOKENS)
    op.execute(COPY_MESSAGE_TOKENS)
    op.create_foreign_key(
        op.f('fk_cost_amounts_session_id_agent_sessions'), 'cost_amounts', 'agent_sessions', ['session_id'], ['id'], ondelete='CASCADE'
    )
    op.create_foreign_key(
        op.f('fk_cost_amounts_span_id_worklog_spans'), 'cost_amounts', 'worklog_spans', ['span_id'], ['id'], ondelete='SET NULL'
    )
    op.create_primary_key(op.f('pk_cost_amounts'), 'cost_amounts', ['key', 'kind'])
    op.create_index('idx_cost_amounts_kind', 'cost_amounts', ['kind'], unique=False)
    op.create_index('idx_cost_amounts_session_id', 'cost_amounts', ['session_id'], unique=False)
    op.create_index('idx_cost_amounts_span_id', 'cost_amounts', ['span_id'], unique=False)
    op.create_index('idx_cost_amounts_spent_ts', 'cost_amounts', ['spent_ts'], unique=False)


def downgrade() -> None:
    op.execute('DROP TRIGGER forward_message_tokens_to_cost_amounts ON message_tokens')
    op.execute('DROP FUNCTION forward_message_tokens_to_cost_amounts()')
    op.drop_table('cost_amounts')
