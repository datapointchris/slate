"""serve the audit trail in commit order and keep each upkeep pass

Revision ID: 930e3ff098c9
Revises: 8ceedf93e9c4
Create Date: 2026-11-30 23:11:32.622707

The trail gains `xact_id`, the writing transaction's id, so `GET /changes` serves rows in commit
order under a watermark. The column is added bare, then given its default in a second statement.
PostgreSQL evaluates a default given in `ADD COLUMN` once, so the one-statement form would stamp
every existing row with this migration's id, and the first pass would read the whole history. The
rows before it keep a null `xact_id`, and the feed never serves one.

The trail also gains `session_id`, the agent session the request named in its baggage, which the
trigger now writes. The first feed epoch, and the tables an upkeep pass and an initiative's fold
keep, are created here. Autogenerate does not see the trigger function or the epoch row, so both
are written by hand.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from slate.models.record_change import Xid8

# revision identifiers, used by Alembic.
revision = '930e3ff098c9'
down_revision = '8ceedf93e9c4'
branch_labels = None
depends_on = None

# The trigger function writing the request's agent session into each row.
RECORD_FUNCTION_WITH_SESSION = """
CREATE OR REPLACE FUNCTION audit_trail_record() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    ignored text[] := coalesce(
        (SELECT ignored_columns FROM audit_trail_tables WHERE table_schema = TG_TABLE_SCHEMA AND table_name = TG_TABLE_NAME),
        '{}'
    );
    old_row jsonb := CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) - ignored END;
    new_row jsonb := CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) - ignored END;
    primary_key_text text;
    written jsonb;
BEGIN
    SELECT string_agg(coalesce(new_row, old_row) ->> a.attname, ',' ORDER BY k.position) INTO primary_key_text
    FROM pg_index AS i
    CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, position)
    JOIN pg_attribute AS a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
    WHERE i.indrelid = TG_RELID AND i.indisprimary;

    IF TG_OP = 'INSERT' THEN
        SELECT jsonb_object_agg(n.key, jsonb_build_object('new', n.value)) INTO written FROM jsonb_each(new_row) AS n;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT jsonb_object_agg(o.key, jsonb_build_object('old', o.value)) INTO written FROM jsonb_each(old_row) AS o;
    ELSE
        SELECT jsonb_object_agg(n.key, jsonb_build_object('old', o.value, 'new', n.value)) INTO written
        FROM jsonb_each(new_row) AS n JOIN jsonb_each(old_row) AS o ON o.key = n.key
        WHERE n.value IS DISTINCT FROM o.value;
    END IF;
    IF written IS NULL THEN
        RETURN NULL;
    END IF;

    INSERT INTO audit_trail
        (table_name, record_id, operation, changes, actor, request_id, job_run_id, traceparent, baggage, flow_id, session_id)
    VALUES (
        CASE WHEN TG_TABLE_SCHEMA = 'public' THEN TG_TABLE_NAME ELSE TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME END,
        coalesce(primary_key_text, ''),
        lower(TG_OP),
        written,
        nullif(current_setting('audit.actor', true), ''),
        nullif(current_setting('audit.request_id', true), ''),
        nullif(current_setting('audit.job_run_id', true), ''),
        nullif(current_setting('audit.traceparent', true), ''),
        nullif(current_setting('audit.baggage', true), ''),
        nullif(current_setting('audit.flow_id', true), ''),
        nullif(current_setting('audit.session_id', true), '')
    );
    RETURN NULL;
END;
$$;
"""

# The function as 6d88eaec7184 left it.
RECORD_FUNCTION_WITHOUT_SESSION = """
CREATE OR REPLACE FUNCTION audit_trail_record() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    ignored text[] := coalesce(
        (SELECT ignored_columns FROM audit_trail_tables WHERE table_schema = TG_TABLE_SCHEMA AND table_name = TG_TABLE_NAME),
        '{}'
    );
    old_row jsonb := CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) - ignored END;
    new_row jsonb := CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) - ignored END;
    primary_key_text text;
    written jsonb;
BEGIN
    SELECT string_agg(coalesce(new_row, old_row) ->> a.attname, ',' ORDER BY k.position) INTO primary_key_text
    FROM pg_index AS i
    CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, position)
    JOIN pg_attribute AS a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
    WHERE i.indrelid = TG_RELID AND i.indisprimary;

    IF TG_OP = 'INSERT' THEN
        SELECT jsonb_object_agg(n.key, jsonb_build_object('new', n.value)) INTO written FROM jsonb_each(new_row) AS n;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT jsonb_object_agg(o.key, jsonb_build_object('old', o.value)) INTO written FROM jsonb_each(old_row) AS o;
    ELSE
        SELECT jsonb_object_agg(n.key, jsonb_build_object('old', o.value, 'new', n.value)) INTO written
        FROM jsonb_each(new_row) AS n JOIN jsonb_each(old_row) AS o ON o.key = n.key
        WHERE n.value IS DISTINCT FROM o.value;
    END IF;
    IF written IS NULL THEN
        RETURN NULL;
    END IF;

    INSERT INTO audit_trail
        (table_name, record_id, operation, changes, actor, request_id, job_run_id, traceparent, baggage, flow_id)
    VALUES (
        CASE WHEN TG_TABLE_SCHEMA = 'public' THEN TG_TABLE_NAME ELSE TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME END,
        coalesce(primary_key_text, ''),
        lower(TG_OP),
        written,
        nullif(current_setting('audit.actor', true), ''),
        nullif(current_setting('audit.request_id', true), ''),
        nullif(current_setting('audit.job_run_id', true), ''),
        nullif(current_setting('audit.traceparent', true), ''),
        nullif(current_setting('audit.baggage', true), ''),
        nullif(current_setting('audit.flow_id', true), '')
    );
    RETURN NULL;
END;
$$;
"""


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        'feed_epochs',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('started_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('after_row_id', sa.BigInteger(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_feed_epochs')),
    )
    op.create_table(
        'initiative_folds',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('number', sa.BigInteger(), nullable=False),
        sa.Column('into_number', sa.BigInteger(), nullable=False),
        sa.Column('folded_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('folded_by', sa.Text(), nullable=False),
        sa.Column('record_row', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('initiative_row', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('moved_issue_ids', postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('moved_document_ids', postgresql.ARRAY(sa.BigInteger()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('undone_ts', sa.DateTime(timezone=True), nullable=True),
        sa.Column('undone_by', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_initiative_folds')),
    )
    op.create_index(op.f('ix_initiative_folds_number'), 'initiative_folds', ['number'], unique=False)
    op.create_table(
        'upkeep_passes',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('state', sa.Text(), server_default='open', nullable=False),
        sa.Column('opened_by', sa.Text(), nullable=False),
        sa.Column('opened_session', sa.Text(), nullable=True),
        sa.Column('opened_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('lease_until_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('epoch_id', sa.BigInteger(), nullable=False),
        sa.Column('from_xact_id', sa.BigInteger(), nullable=False),
        sa.Column('from_row_id', sa.BigInteger(), nullable=False),
        sa.Column('to_xact_id', sa.BigInteger(), nullable=False),
        sa.Column('to_row_id', sa.BigInteger(), nullable=False),
        sa.Column('restored', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('read_due', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('ended_ts', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ended_by', sa.Text(), nullable=True),
        sa.Column('credited_to_pass_id', sa.BigInteger(), nullable=True),
        sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('undone_ts', sa.DateTime(timezone=True), nullable=True),
        sa.Column('undone_by', sa.Text(), nullable=True),
        sa.CheckConstraint("(state = 'open') = (ended_ts IS NULL)", name=op.f('ck_upkeep_passes_upkeep_pass_ending_is_whole')),
        sa.CheckConstraint("state IN ('open', 'finished', 'abandoned')", name=op.f('ck_upkeep_passes_upkeep_pass_state_is_known')),
        sa.ForeignKeyConstraint(
            ['credited_to_pass_id'], ['upkeep_passes.id'], name=op.f('fk_upkeep_passes_credited_to_pass_id_upkeep_passes')
        ),
        sa.ForeignKeyConstraint(['epoch_id'], ['feed_epochs.id'], name=op.f('fk_upkeep_passes_epoch_id_feed_epochs')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_upkeep_passes')),
    )
    op.create_index(
        'uq_upkeep_passes_one_open', 'upkeep_passes', [sa.literal_column('(true)')], unique=True, postgresql_where=sa.text("state = 'open'")
    )
    op.create_table(
        'upkeep_findings',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('numbers', postgresql.ARRAY(sa.BigInteger()), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('found_pass_id', sa.BigInteger(), nullable=False),
        sa.Column('briefed_pass_id', sa.BigInteger(), nullable=False),
        sa.Column('state', sa.Text(), server_default='owed', nullable=False),
        sa.Column('settled_pass_id', sa.BigInteger(), nullable=True),
        sa.Column('settled_ts', sa.DateTime(timezone=True), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.CheckConstraint("(state = 'owed') = (settled_ts IS NULL)", name=op.f('ck_upkeep_findings_upkeep_finding_settling_is_whole')),
        sa.CheckConstraint(
            "kind IN ('overlap', 'duplicate', 'missing_edge', 'cluster', 'due')",
            name=op.f('ck_upkeep_findings_upkeep_finding_kind_is_known'),
        ),
        sa.CheckConstraint("state IN ('owed', 'written', 'left')", name=op.f('ck_upkeep_findings_upkeep_finding_state_is_known')),
        sa.ForeignKeyConstraint(
            ['briefed_pass_id'], ['upkeep_passes.id'], name=op.f('fk_upkeep_findings_briefed_pass_id_upkeep_passes'), ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['found_pass_id'], ['upkeep_passes.id'], name=op.f('fk_upkeep_findings_found_pass_id_upkeep_passes'), ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['settled_pass_id'], ['upkeep_passes.id'], name=op.f('fk_upkeep_findings_settled_pass_id_upkeep_passes'), ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_upkeep_findings')),
    )
    op.create_index('idx_upkeep_findings_key', 'upkeep_findings', ['key'], unique=False)
    op.create_index('uq_upkeep_findings_owed_key', 'upkeep_findings', ['key'], unique=True, postgresql_where=sa.text("state = 'owed'"))
    op.add_column('audit_trail', sa.Column('xact_id', Xid8(), nullable=True))
    op.alter_column('audit_trail', 'xact_id', server_default=sa.text('pg_current_xact_id()'))
    op.add_column('audit_trail', sa.Column('session_id', sa.Text(), nullable=True))
    op.create_index(
        'idx_audit_trail_job_run_id', 'audit_trail', ['job_run_id'], unique=False, postgresql_where=sa.text('job_run_id IS NOT NULL')
    )
    op.create_index('ix_audit_trail_xact_id_id', 'audit_trail', ['xact_id', 'id'], unique=False)
    op.execute(RECORD_FUNCTION_WITH_SESSION)
    op.execute("INSERT INTO feed_epochs (after_row_id, reason) SELECT coalesce(max(id), 0), 'migration' FROM audit_trail")
    # ### end Alembic commands ###


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.execute(RECORD_FUNCTION_WITHOUT_SESSION)
    op.drop_index('ix_audit_trail_xact_id_id', table_name='audit_trail')
    op.drop_index('idx_audit_trail_job_run_id', table_name='audit_trail', postgresql_where=sa.text('job_run_id IS NOT NULL'))
    op.drop_column('audit_trail', 'session_id')
    op.drop_column('audit_trail', 'xact_id')
    op.drop_index('uq_upkeep_findings_owed_key', table_name='upkeep_findings', postgresql_where=sa.text("state = 'owed'"))
    op.drop_index('idx_upkeep_findings_key', table_name='upkeep_findings')
    op.drop_table('upkeep_findings')
    op.drop_index('uq_upkeep_passes_one_open', table_name='upkeep_passes', postgresql_where=sa.text("state = 'open'"))
    op.drop_table('upkeep_passes')
    op.drop_index(op.f('ix_initiative_folds_number'), table_name='initiative_folds')
    op.drop_table('initiative_folds')
    op.drop_table('feed_epochs')
    # ### end Alembic commands ###
