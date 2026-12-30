"""store each artifact version's bytes beside the record's documents

Revision ID: f8a84b313cd4
Revises: 75fd84b218fb
Create Date: 2026-12-30 19:21:27.074598

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'f8a84b313cd4'
down_revision = '75fd84b218fb'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'artifacts',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('record_number', sa.BigInteger(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('created_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name=op.f('ck_artifacts_name_shape')),
        sa.ForeignKeyConstraint(
            ['record_number'], ['records.number'], name=op.f('fk_artifacts_record_number_records'), ondelete='RESTRICT'
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_artifacts')),
        sa.UniqueConstraint('record_number', 'name', name='uq_artifacts_one_name_on_a_record'),
    )
    op.create_table(
        'artifact_redirects',
        sa.Column('record_number', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('artifact_id', sa.BigInteger(), nullable=False),
        sa.Column('redirected_ts', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ['artifact_id'], ['artifacts.id'], name=op.f('fk_artifact_redirects_artifact_id_artifacts'), ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('record_number', 'name', name=op.f('pk_artifact_redirects')),
    )
    op.create_index('idx_artifact_redirects_artifact_id', 'artifact_redirects', ['artifact_id'], unique=False)
    op.create_table(
        'artifact_versions',
        sa.Column('artifact_id', sa.BigInteger(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content_type', sa.Text(), nullable=False),
        sa.Column('byte_count', sa.BigInteger(), nullable=False),
        sa.Column('content_digest', sa.Text(), nullable=False),
        sa.Column('built_to_artifact_id', sa.BigInteger(), nullable=True),
        sa.Column('built_to_version', sa.Integer(), nullable=True),
        sa.Column('built_to_address', sa.Text(), nullable=True),
        sa.Column('written_by', sa.Text(), nullable=False),
        sa.Column('session_id', sa.Text(), nullable=True),
        sa.Column('worklog_id', sa.BigInteger(), nullable=True),
        sa.Column('written_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('flow_id', sa.Text(), server_default=sa.text("nullif(current_setting('audit.flow_id', true), '')"), nullable=True),
        sa.CheckConstraint("content_digest ~ '^sha256:[0-9a-f]{64}$'", name=op.f('ck_artifact_versions_content_digest_shape')),
        sa.CheckConstraint('(built_to_artifact_id IS NULL) = (built_to_version IS NULL)', name=op.f('ck_artifact_versions_built_to_whole')),
        sa.CheckConstraint(
            'built_to_artifact_id IS NULL OR built_to_address IS NOT NULL', name=op.f('ck_artifact_versions_built_to_named')
        ),
        sa.CheckConstraint('byte_count >= 1', name=op.f('ck_artifact_versions_version_holds_bytes')),
        sa.CheckConstraint('version >= 1', name=op.f('ck_artifact_versions_version_counts_from_one')),
        sa.ForeignKeyConstraint(
            ['artifact_id'], ['artifacts.id'], name=op.f('fk_artifact_versions_artifact_id_artifacts'), ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['built_to_artifact_id', 'built_to_version'],
            ['artifact_versions.artifact_id', 'artifact_versions.version'],
            name='fk_artifact_versions_built_to',
            ondelete='SET NULL',
        ),
        sa.ForeignKeyConstraint(['session_id'], ['agent_sessions.id'], name=op.f('fk_artifact_versions_session_id_agent_sessions')),
        sa.ForeignKeyConstraint(
            ['worklog_id'], ['worklogs.id'], name=op.f('fk_artifact_versions_worklog_id_worklogs'), ondelete='SET NULL'
        ),
        sa.PrimaryKeyConstraint('artifact_id', 'version', name=op.f('pk_artifact_versions')),
    )
    op.create_index('idx_artifact_versions_built_to', 'artifact_versions', ['built_to_artifact_id', 'built_to_version'], unique=False)
    op.create_index('idx_artifact_versions_worklog_id', 'artifact_versions', ['worklog_id'], unique=False)
    op.create_table(
        'artifact_contents',
        sa.Column('artifact_id', sa.BigInteger(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ['artifact_id', 'version'],
            ['artifact_versions.artifact_id', 'artifact_versions.version'],
            name='fk_artifact_contents_version',
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('artifact_id', 'version', name=op.f('pk_artifact_contents')),
        info={'record_changes': False},
    )
    op.add_column(
        'initiative_folds',
        sa.Column('moved_artifact_ids', postgresql.ARRAY(sa.BigInteger()), server_default=sa.text("'{}'"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column('initiative_folds', 'moved_artifact_ids')
    op.drop_table('artifact_contents')
    op.drop_index('idx_artifact_versions_worklog_id', table_name='artifact_versions')
    op.drop_index('idx_artifact_versions_built_to', table_name='artifact_versions')
    op.drop_table('artifact_versions')
    op.drop_index('idx_artifact_redirects_artifact_id', table_name='artifact_redirects')
    op.drop_table('artifact_redirects')
    op.drop_table('artifacts')
