"""keep each span's amounts summed by UTC hour and kind

Revision ID: d2ec1f65d722
Revises: 1ef5ea74cfda
Create Date: 2026-12-28 02:45:00.000000

The focus's usage, the score's spend and each estimate's history summed every moment and amount on
each read. On 2026-12-28 that was 3,936,076 amount rows, and a 30-day sum joined about 1.4M of them,
by full scans of both tables, some 700 times in 15 minutes. `span_hour_amounts` holds the same sums
by span, UTC hour and kind, 82,272 rows that day, and triggers keep them equal to the two tables in
the transaction of each write.

The amount triggers are statement triggers over transition tables, so a report's upsert of hundreds
of amounts changes each bucket once, in bucket order, which every writer shares. A moment's delete
subtracts its amounts in a row trigger before the delete, because the cascade has removed them by the
time a statement trigger runs. The cascaded delete of those amounts then finds no moment and changes
nothing. A moment that moves to another span or hour, including the move to no span that deleting its
span makes, moves its amounts between buckets.

The upgrade first locks each table that a session report writes, in a report's own order. It
creates the triggers before it copies the sums, so no write lands between the copy and the triggers.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'd2ec1f65d722'
down_revision = '1ef5ea74cfda'
branch_labels = None
depends_on = None

HOUR = "date_trunc('hour', {ts}, 'UTC')"

# Adds each delta row's amount and amount_rows to its bucket, then deletes each bucket left with no amount row.
APPLY = """
    INSERT INTO span_hour_amounts AS held (span_id, spent_hour, kind, amount, amount_rows)
    SELECT span_id, spent_hour, kind, sum(amount), sum(amount_rows) FROM ({deltas}) AS deltas
    GROUP BY span_id, spent_hour, kind
    ORDER BY span_id, spent_hour, kind
    ON CONFLICT (span_id, spent_hour, kind) DO UPDATE
        SET amount = held.amount + EXCLUDED.amount, amount_rows = held.amount_rows + EXCLUDED.amount_rows;
    DELETE FROM span_hour_amounts WHERE amount_rows = 0;
"""

AMOUNTS_OF = f"""
SELECT moment.span_id, {HOUR.format(ts='moment.spent_ts')} AS spent_hour, amount.kind,
       {{sign}} amount.amount AS amount, {{sign}} 1 AS amount_rows
FROM {{amounts}} AS amount JOIN cost_moments AS moment ON moment.key = amount.key
"""

MOVED = f"""
SELECT old_rows.span_id AS old_span, {HOUR.format(ts='old_rows.spent_ts')} AS old_hour,
       new_rows.span_id AS new_span, {HOUR.format(ts='new_rows.spent_ts')} AS new_hour, new_rows.key
FROM old_rows JOIN new_rows ON new_rows.key = old_rows.key
WHERE old_rows.span_id IS DISTINCT FROM new_rows.span_id
   OR {HOUR.format(ts='old_rows.spent_ts')} <> {HOUR.format(ts='new_rows.spent_ts')}
"""

MOVED_DELTAS = f"""
SELECT moved.old_span AS span_id, moved.old_hour AS spent_hour, amount.kind, -amount.amount AS amount, -1 AS amount_rows
FROM ({MOVED}) AS moved JOIN cost_amounts AS amount ON amount.key = moved.key
UNION ALL
SELECT moved.new_span, moved.new_hour, amount.kind, amount.amount, 1
FROM ({MOVED}) AS moved JOIN cost_amounts AS amount ON amount.key = moved.key
"""

DELETED_MOMENT_DELTAS = f"""
SELECT OLD.span_id AS span_id, {HOUR.format(ts='OLD.spent_ts')} AS spent_hour, amount.kind,
       -amount.amount AS amount, -1 AS amount_rows
FROM cost_amounts AS amount WHERE amount.key = OLD.key
"""

TRIGGERS = [
    (
        'span_hour_amounts_add_amounts',
        'AFTER INSERT ON cost_amounts REFERENCING NEW TABLE AS added FOR EACH STATEMENT',
        APPLY.format(deltas=AMOUNTS_OF.format(sign='', amounts='added')),
        'NULL',
    ),
    (
        'span_hour_amounts_change_amounts',
        'AFTER UPDATE ON cost_amounts REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT',
        APPLY.format(
            deltas=AMOUNTS_OF.format(sign='-', amounts='old_rows') + ' UNION ALL ' + AMOUNTS_OF.format(sign='', amounts='new_rows')
        ),
        'NULL',
    ),
    (
        'span_hour_amounts_delete_amounts',
        'AFTER DELETE ON cost_amounts REFERENCING OLD TABLE AS removed FOR EACH STATEMENT',
        APPLY.format(deltas=AMOUNTS_OF.format(sign='-', amounts='removed')),
        'NULL',
    ),
    (
        'span_hour_amounts_move_moments',
        'AFTER UPDATE ON cost_moments REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT',
        APPLY.format(deltas=MOVED_DELTAS),
        'NULL',
    ),
    (
        'span_hour_amounts_delete_moment',
        'BEFORE DELETE ON cost_moments FOR EACH ROW',
        APPLY.format(deltas=DELETED_MOMENT_DELTAS),
        'OLD',
    ),
]

COPY_SUMS = f"""
INSERT INTO span_hour_amounts (span_id, spent_hour, kind, amount, amount_rows)
SELECT moment.span_id, {HOUR.format(ts='moment.spent_ts')}, amount.kind, sum(amount.amount), count(*)
FROM cost_amounts AS amount JOIN cost_moments AS moment ON moment.key = amount.key
GROUP BY 1, 2, 3
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.execute('LOCK TABLE agent_sessions, worklog_spans, cost_moments, cost_amounts IN SHARE ROW EXCLUSIVE MODE')
    op.create_table(
        'span_hour_amounts',
        sa.Column('id', sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column('span_id', sa.BigInteger(), nullable=True),
        sa.Column('spent_hour', sa.DateTime(timezone=True), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('amount', sa.Double(), nullable=False),
        sa.Column('amount_rows', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_span_hour_amounts')),
        info={'record_changes': False},
    )
    op.create_index(
        'uq_span_hour_amounts_bucket',
        'span_hour_amounts',
        ['span_id', 'spent_hour', 'kind'],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_index('idx_span_hour_amounts_spent_hour', 'span_hour_amounts', ['spent_hour'])
    op.create_index('idx_span_hour_amounts_emptied', 'span_hour_amounts', ['amount_rows'], postgresql_where=sa.text('amount_rows = 0'))
    for name, timing, body, returned in TRIGGERS:
        op.execute(f'CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$\nBEGIN\n{body}\n    RETURN {returned};\nEND $$')
        op.execute(f'CREATE TRIGGER {name} {timing} EXECUTE FUNCTION {name}()')
    op.execute(COPY_SUMS)


def downgrade() -> None:
    for name, timing, _, _ in reversed(TRIGGERS):
        table = timing.split(' ON ')[1].split()[0]
        op.execute(f'DROP TRIGGER {name} ON {table}')
        op.execute(f'DROP FUNCTION {name}()')
    op.drop_table('span_hour_amounts')
