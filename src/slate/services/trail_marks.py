"""Where the audit trail stood when a value was derived, so a later read can tell whether any write has committed since.

Every write to a slate table leaves a row in `audit_trail` in its own transaction. A table that opts
out is written only beside an audited row: a session's `message_tokens` beside its
`agent_sessions` row, and a record's estimates beside the record or the upkeep pass. So the trail
rows that a transaction sees stand for the committed state of every table.

A mark holds the watermark `pg_snapshot_xmin(pg_current_snapshot())`, the oldest transaction still
running, and how many trail rows at or above it were visible. Every transaction below the
watermark has ended, so no row below it appears later. Each later commit adds rows at or above it,
so the count only grows, and an equal count says that nothing has committed since. The trail's
largest `id` would miss a transaction that drew its `id` early and committed late, which is why
`change_feed` orders by `xact_id` too. The count covers only rows written since the oldest running
transaction began, which the `(xact_id, id)` index reads in a fraction of a millisecond.

A transaction that has written sees its own uncommitted rows, so its count says nothing about
what has committed.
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


@dataclass(frozen=True)
class TrailMark:
    """The trail as one transaction saw it: the database and its server's start, the watermark, and the rows at or above it."""

    database: str
    watermark: int
    rows: int


def database_identity() -> ColumnElement[str]:
    """The database, and when its server started, so one process reading two databases, or a restored one, never mixes them."""
    return func.concat(func.current_database(), ' ', cast(func.pg_postmaster_start_time(), Text))


def rows_from(lowest: ColumnElement) -> ScalarSelect[int]:
    return select(func.count()).select_from(models.RecordChange).where(models.RecordChange.xact_id >= lowest).scalar_subquery()


def mark_trail(session: Session) -> TrailMark:
    row = session.execute(
        select(database_identity().label('database'), cast(watermark(), Text).label('watermark'), rows_from(watermark()).label('rows'))
    ).one()
    return TrailMark(row.database, int(row.watermark), row.rows)


def committed_since(session: Session, mark: TrailMark | None) -> bool | None:
    """Whether any write has committed since `mark`, and True where nothing was marked.

    None where this transaction has written, because it counts its own rows as well.
    """
    if mark is None:
        writing = session.scalar(select(func.pg_current_xact_id_if_assigned().is_not(None)))
        return None if writing else True
    row = session.execute(
        select(
            func.pg_current_xact_id_if_assigned().is_not(None).label('writing'),
            database_identity().label('database'),
            rows_from(as_xid8(mark.watermark)).label('rows'),
        )
    ).one()
    if row.writing:
        return None
    return row.database != mark.database or row.rows != mark.rows
