"""count each session's cost as amounts by kind, per reported moment

Revision ID: 0163b96d906e
Revises: ed648feb00bf
Create Date: 2026-12-01 12:32:54.535425

Each row of `cost_moments` is one moment a session reported, keyed by the reporter's key, and each
row of `cost_amounts` is one kind's amount at that moment. So a deployment counts cost in the kinds
its weights declare. Every `message_tokens` row is copied into one moment and four amounts, one per
token kind. The release before this one, and every CLI installed before it, still write
`message_tokens` through `PUT /sessions/{id}/usage`. So a trigger forwards each insert, update and
delete there until `message_tokens` is dropped.

The upgrade first locks `agent_sessions`, `worklog_spans` and `message_tokens`, in that order. A
session report takes them in that order too, so the two wait on each other rather than deadlock.
`lock_timeout` fails the upgrade rather than queueing every writer behind a long transaction, and the
migration job runs it again. The trigger is created before the copy, so no write lands between the
two. The keys and indexes are added after the copy, because checking each copied row against its
foreign keys took most of the upgrade's time.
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
        DELETE FROM cost_moments WHERE key = OLD.key AND session_id = OLD.session_id;
        RETURN OLD;
    END IF;
    INSERT INTO cost_moments AS held (key, session_id, spent_ts, model, subagent, span_id)
    VALUES (NEW.key, NEW.session_id, NEW.written_ts, NEW.model, NEW.subagent, NEW.span_id)
    ON CONFLICT (key) DO UPDATE SET
        spent_ts = EXCLUDED.spent_ts, model = EXCLUDED.model, subagent = EXCLUDED.subagent, span_id = EXCLUDED.span_id
    WHERE held.session_id = EXCLUDED.session_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    INSERT INTO cost_amounts AS held (key, kind, amount)
    SELECT NEW.key, kinds.kind, kinds.amount FROM {TOKEN_KINDS.format(row='NEW')}
    ON CONFLICT (key, kind) DO UPDATE SET amount = GREATEST(held.amount, EXCLUDED.amount);
    RETURN NEW;
END $$;

CREATE TRIGGER forward_message_tokens_to_cost_amounts AFTER INSERT OR UPDATE OR DELETE ON message_tokens
    FOR EACH ROW EXECUTE FUNCTION forward_message_tokens_to_cost_amounts();
"""

COPY_MOMENTS = """
INSERT INTO cost_moments (key, session_id, spent_ts, model, subagent, span_id)
SELECT key, session_id, written_ts, model, subagent, span_id FROM message_tokens
"""

COPY_AMOUNTS = f"""
INSERT INTO cost_amounts (key, kind, amount)
SELECT message.key, kinds.kind, kinds.amount FROM message_tokens AS message CROSS JOIN LATERAL {TOKEN_KINDS.format(row='message')}
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.execute('LOCK TABLE agent_sessions, worklog_spans, message_tokens IN SHARE ROW EXCLUSIVE MODE')
    op.create_table(
        'cost_moments',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('spent_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('model', sa.Text(), nullable=True),
        sa.Column('subagent', sa.Text(), nullable=True),
        sa.Column('span_id', sa.BigInteger(), nullable=True),
        info={'record_changes': False},
    )
    op.create_table(
        'cost_amounts',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('amount', sa.Double(), nullable=False),
        sa.CheckConstraint('amount >= 0', name=op.f('ck_cost_amounts_amount_is_not_negative')),
        info={'record_changes': False},
    )
    op.execute(FORWARD_MESSAGE_TOKENS)
    op.execute(COPY_MOMENTS)
    op.execute(COPY_AMOUNTS)
    op.create_primary_key(op.f('pk_cost_moments'), 'cost_moments', ['key'])
    op.create_primary_key(op.f('pk_cost_amounts'), 'cost_amounts', ['key', 'kind'])
    op.create_foreign_key(
        op.f('fk_cost_moments_session_id_agent_sessions'), 'cost_moments', 'agent_sessions', ['session_id'], ['id'], ondelete='CASCADE'
    )
    op.create_foreign_key(
        op.f('fk_cost_moments_span_id_worklog_spans'), 'cost_moments', 'worklog_spans', ['span_id'], ['id'], ondelete='SET NULL'
    )
    op.create_foreign_key(op.f('fk_cost_amounts_key_cost_moments'), 'cost_amounts', 'cost_moments', ['key'], ['key'], ondelete='CASCADE')
    op.create_index('idx_cost_moments_session_id', 'cost_moments', ['session_id'], unique=False)
    op.create_index('idx_cost_moments_span_id', 'cost_moments', ['span_id'], unique=False)
    op.create_index('idx_cost_moments_spent_ts', 'cost_moments', ['spent_ts'], unique=False)
    op.create_index('idx_cost_amounts_kind', 'cost_amounts', ['kind'], unique=False)


def downgrade() -> None:
    op.execute('DROP TRIGGER forward_message_tokens_to_cost_amounts ON message_tokens')
    op.execute('DROP FUNCTION forward_message_tokens_to_cost_amounts()')
    op.drop_table('cost_amounts')
    op.drop_table('cost_moments')
