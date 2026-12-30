"""keep the cost rates each price reads, and each estimate's halves' compactions

Revision ID: a6ff7a872bc1
Revises: e57ae69c542f
Create Date: 2026-12-30 08:50:42.314872

The size gate prices an issue whole against its two halves, at rates the warehouse measures. Each
`cost_rates` row is one event's rate under one run kind, a null run kind being the rate across
every run kind. So its unique index treats nulls as equal. Each issue estimate's new column holds
each half's largest-session p50 compactions, and is null on every estimate written before it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'a6ff7a872bc1'
down_revision = 'e57ae69c542f'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'cost_rates',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('event', sa.Text(), nullable=False),
        sa.Column('run_kind', sa.Text(), nullable=True),
        sa.Column('window_start_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('window_end_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('count', sa.Integer(), nullable=False),
        sa.Column('p50', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('p90', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('pushed_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('pushed_by', sa.Text(), nullable=False),
        sa.CheckConstraint(
            "event IN ('session_start', 'compaction', 'review_round')", name=op.f('ck_cost_rates_cost_rate_event_is_declared')
        ),
        sa.CheckConstraint('count >= 1', name=op.f('ck_cost_rates_cost_rate_counts_an_event')),
        sa.CheckConstraint('window_start_ts < window_end_ts', name=op.f('ck_cost_rates_cost_rate_window_is_ordered')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_cost_rates')),
    )
    op.create_index('uq_cost_rates_event_run_kind', 'cost_rates', ['event', 'run_kind'], unique=True, postgresql_nulls_not_distinct=True)
    op.add_column('record_estimates', sa.Column('compactions_session_p50_of_halves', postgresql.ARRAY(sa.Double()), nullable=True))
    op.add_column('record_estimates', sa.Column('history_records_with_compactions', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('record_estimates', 'history_records_with_compactions')
    op.drop_column('record_estimates', 'compactions_session_p50_of_halves')
    op.drop_index('uq_cost_rates_event_run_kind', table_name='cost_rates', postgresql_nulls_not_distinct=True)
    op.drop_table('cost_rates')
