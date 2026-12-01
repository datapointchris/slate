"""record what each planning step's review caught

Revision ID: ffc4e9399602
Revises: 0163b96d906e
Create Date: 2026-12-01 14:43:32.945851

`step_outcomes` holds one row per initiative and step: the points its review accepted, changed
and rejected. The audit trail attaches its trigger once the run reaches head.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'ffc4e9399602'
down_revision = '0163b96d906e'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'step_outcomes',
        sa.Column('initiative_number', sa.BigInteger(), nullable=False),
        sa.Column('step', sa.Text(), nullable=False),
        sa.Column('accepted', sa.Integer(), nullable=False),
        sa.Column('changed', sa.Integer(), nullable=False),
        sa.Column('rejected', sa.Integer(), nullable=False),
        sa.Column('recorded_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('recorded_by', sa.Text(), nullable=False),
        sa.CheckConstraint("step IN ('shape', 'design', 'preflight', 'retro')", name=op.f('ck_step_outcomes_reviewed_step')),
        sa.CheckConstraint('accepted >= 0 AND changed >= 0 AND rejected >= 0', name=op.f('ck_step_outcomes_counts_not_negative')),
        sa.ForeignKeyConstraint(
            ['initiative_number'], ['records.number'], name=op.f('fk_step_outcomes_initiative_number_records'), ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(['step'], ['worklog_steps.name'], name=op.f('fk_step_outcomes_step_worklog_steps')),
        sa.PrimaryKeyConstraint('initiative_number', 'step', name=op.f('pk_step_outcomes')),
    )


def downgrade() -> None:
    op.drop_table('step_outcomes')
