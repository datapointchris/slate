"""Where the audit trail stood when a value was derived, so a later read can tell whether any write has committed since.

Every write to a slate table leaves a row in `audit_trail` in its own transaction. Each table or
column that opts out with `RECORDED: False` is in `UNRECORDED_WRITES`, beside why a write to it
leaves no held score stale. So the trail rows that a transaction sees stand for the committed state
that a score reads.

A mark holds the watermark `pg_snapshot_xmin(pg_current_snapshot())`, the oldest transaction still
running, and how many trail rows at or above it were visible. Every transaction below the
watermark has ended, so no row below it appears later. Each later commit adds rows at or above it,
so the count only grows, and an equal count says that nothing has committed since. The trail's
largest `id` would miss a transaction that drew its `id` early and committed late, which is why
`change_feed` orders by `xact_id` too. The count covers only rows written since the oldest running
transaction began, so it scans a short range of the `(xact_id, id)` index.

A transaction that has written sees its own uncommitted rows, so its count says nothing about
what has committed.

The count leaves out the trail rows of each table in `TAKEN_ONCE_HELD_FOR_PASSES`. Those writes
arrive in streams, and a score takes them at its next derivation, at most `HELD_FOR` later.
`mark_table` counts one such table's rows alone, for a read that answers them exactly, as a
conditional read of spend does.

A check stops counting one row past the mark's own count, because that row already says that a
write committed. So an old mark costs no more counted rows to check than a fresh one.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import ColumnElement
from sqlalchemy import ScalarSelect
from sqlalchemy import Text
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.services.change_feed import as_xid8
from slate.services.change_feed import watermark

# The audited writes that an estimate and its kinds are written beside.
ESTIMATE_WRITTEN_BESIDE = (
    "it is written beside its record's or a worklog's insert, a promotion, an issue's edit, or an upkeep finish's audited state"
)

# Each table, or `table.column`, that opts out of the trail, and why a write to it leaves no held score stale.
# A test fails while the models declare an opt-out missing here.
UNRECORDED_WRITES = {
    'artifact_contents': 'it is written beside its audited artifact_versions row, and no score reads it',
    'audit_trail': 'it is the trail',
    'audit_trail_tables': 'no score reads it',
    'cost_amounts': "it is written beside its session's audited usage_reported_ts, which a score takes within HELD_FOR",
    'cost_moments': "it is written beside its session's audited usage_reported_ts, which a score takes within HELD_FOR",
    'feed_epochs': 'no score reads it',
    'record_estimates': ESTIMATE_WRITTEN_BESIDE,
    'record_estimate_kinds': ESTIMATE_WRITTEN_BESIDE,
    'span_hour_amounts': 'its triggers write it beside cost_moments and cost_amounts, so a score takes it as it takes them',
    'upkeep_findings': 'no score reads it',
    'upkeep_passes.lease_until_ts': 'no score reads it',
}

# Each audited table whose committed writes end no held derivation, and why a score may take them up to HELD_FOR late.
TAKEN_ONCE_HELD_FOR_PASSES = {
    'agent_sessions': (
        "a session's row moves only when slate first sees it and when a report changes its amounts. Amounts reach a"
        ' score only as spend. A reporter sends many reports a minute, so each would end the derivation that every'
        ' scored read waits on'
    ),
}


@dataclass(frozen=True)
class TrailMark:
    """The trail as one transaction saw it: the database and its server's start, the watermark, and the rows at or above it.

    `table` None counts the rows of every table but those in `TAKEN_ONCE_HELD_FOR_PASSES`. A
    table's name counts that one table's rows, as `mark_table` reads them.
    """

    database: str
    watermark: int
    rows: int
    table: str | None = None


def database_identity() -> ColumnElement[str]:
    """The database, and when its server started, so one process reading two databases, or a restored one, never mixes them."""
    return func.concat(func.current_database(), ' ', cast(func.pg_postmaster_start_time(), Text))


def rows_from(lowest: ColumnElement, table: str | None = None, up_to: int | None = None) -> ScalarSelect[int]:
    """The trail rows at or above `lowest` that a mark over `table` counts, stopping at `up_to` where one is given.

    A count that reaches one more than a mark's own already says that a write committed, so a
    check stops there rather than scan every row written since.
    """
    counted = (
        models.RecordChange.table_name.not_in(TAKEN_ONCE_HELD_FOR_PASSES) if table is None else models.RecordChange.table_name == table
    )
    rows = select(models.RecordChange.id).where(models.RecordChange.xact_id >= lowest, counted)
    if up_to is not None:
        rows = rows.limit(up_to)
    return select(func.count()).select_from(rows.subquery()).scalar_subquery()


def mark_trail(session: Session) -> TrailMark:
    row = session.execute(
        select(database_identity().label('database'), cast(watermark(), Text).label('watermark'), rows_from(watermark()).label('rows'))
    ).one()
    return TrailMark(row.database, int(row.watermark), row.rows)


def mark_table(session: Session, table: str) -> TrailMark:
    """A mark over one table's trail rows, such as `agent_sessions`, whose writes `mark_trail` leaves out of its count."""
    row = session.execute(
        select(
            database_identity().label('database'), cast(watermark(), Text).label('watermark'), rows_from(watermark(), table).label('rows')
        )
    ).one()
    return TrailMark(row.database, int(row.watermark), row.rows, table)


def has_written(session: Session) -> bool:
    """Whether this transaction has written, so that each count it reads holds its own uncommitted rows."""
    return bool(session.scalar(select(func.pg_current_xact_id_if_assigned().is_not(None))))


def committed_since(session: Session, mark: TrailMark | None) -> bool | None:
    """Whether any write has committed since `mark`, and True where nothing was marked.

    None where this transaction has written, because it counts its own rows as well.
    """
    if mark is None:
        return None if has_written(session) else True
    row = session.execute(
        select(
            func.pg_current_xact_id_if_assigned().is_not(None).label('writing'),
            database_identity().label('database'),
            rows_from(as_xid8(mark.watermark), mark.table, mark.rows + 1).label('rows'),
        )
    ).one()
    if row.writing:
        return None
    return row.database != mark.database or row.rows != mark.rows
