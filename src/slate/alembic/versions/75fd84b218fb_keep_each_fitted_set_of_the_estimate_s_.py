"""keep each fitted set of the estimate's constants, and the set each estimate drew with

Revision ID: 75fd84b218fb
Revises: a6ff7a872bc1
Create Date: 2026-12-30 12:51:07.688212

A fit writes one `estimate_params` row: the six distance weights and `nearest` it found, the window
of completed issues it scored them over, and the score of the set in force before it over the same
issues. The row names the weights file that weighed what each issue spent. The newest row is in
force. No row is written here, so the code's constants hold until the first fit. Each estimate's
new `params_id` names the set it drew with, and is null on every estimate written before it, as on
each drawn with the code's constants.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '75fd84b218fb'
down_revision = 'a6ff7a872bc1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'estimate_params',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('fitted_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('fitted_by', sa.Text(), nullable=False),
        sa.Column('weights_id', sa.BigInteger(), nullable=True),
        sa.Column('nearest', sa.Integer(), nullable=False),
        sa.Column('other_type', sa.Double(), nullable=False),
        sa.Column('other_repo', sa.Double(), nullable=False),
        sa.Column('other_landing', sa.Double(), nullable=False),
        sa.Column('other_membership', sa.Double(), nullable=False),
        sa.Column('length_ratio', sa.Double(), nullable=False),
        sa.Column('paths_ratio', sa.Double(), nullable=False),
        sa.Column('window_start_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('window_end_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('targets', sa.Integer(), nullable=False),
        sa.Column('error', sa.Double(), nullable=False),
        sa.Column('coverage', sa.Double(), nullable=False),
        sa.Column('previous_params_id', sa.BigInteger(), nullable=True),
        sa.Column('previous_error', sa.Double(), nullable=False),
        sa.Column('previous_coverage', sa.Double(), nullable=False),
        sa.Column('sets_scored', sa.Integer(), nullable=False),
        sa.Column('search_seconds', sa.Double(), nullable=False),
        sa.Column('search_converged', sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            'coverage BETWEEN 0 AND 1 AND previous_coverage BETWEEN 0 AND 1',
            name=op.f('ck_estimate_params_coverage_is_a_share'),
        ),
        sa.CheckConstraint('nearest >= 5', name=op.f('ck_estimate_params_nearest_reaches_an_estimate')),
        sa.CheckConstraint(
            'other_type >= 0 AND other_repo >= 0 AND other_landing >= 0 AND other_membership >= 0 AND length_ratio >= 0 '
            'AND paths_ratio >= 0',
            name=op.f('ck_estimate_params_weights_are_not_negative'),
        ),
        sa.CheckConstraint('targets >= 1', name=op.f('ck_estimate_params_scored_a_target')),
        sa.CheckConstraint('window_start_ts < window_end_ts', name=op.f('ck_estimate_params_window_is_ordered')),
        sa.ForeignKeyConstraint(
            ['previous_params_id'], ['estimate_params.id'], name=op.f('fk_estimate_params_previous_params_id_estimate_params')
        ),
        sa.ForeignKeyConstraint(['weights_id'], ['applied_weights.id'], name=op.f('fk_estimate_params_weights_id_applied_weights')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_estimate_params')),
    )
    op.add_column('record_estimates', sa.Column('params_id', sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f('fk_record_estimates_params_id_estimate_params'), 'record_estimates', 'estimate_params', ['params_id'], ['id']
    )


def downgrade() -> None:
    op.drop_constraint(op.f('fk_record_estimates_params_id_estimate_params'), 'record_estimates', type_='foreignkey')
    op.drop_column('record_estimates', 'params_id')
    op.drop_table('estimate_params')
