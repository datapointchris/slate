"""Which worklogs and claims read differently than they did at a time, so a reader that keeps a copy asks for those alone.

A worklog's row and a claim's are derived on each read from several tables, and neither stores
when it last changed. The audit trail holds every write to each of those tables with its
`changed_ts`, so the trail rows written since the time name the rows that moved.

`worklog_parts` holds one `Part` for each input that `worklog_views` reads, and `claim_parts` one
for each that `claims_on_records` reads. Each part names the tables whose writes it follows. The
tables that hang off a worklog or a claim come from the schema's cascading keys, as the change feed
reads them. `test_changed_since_follows_every_table_that_the_views_read` runs both views and fails
on a table that no part names and `MOVED_WITH` does not list.

A claim that lapses writes nothing, so each unended claim whose expiry passed since the time is
added from its `expires_ts`.

`changed_ts` is when the writing transaction began. A transaction can begin before the time and
commit after the caller's last read, and its write is then left out. So a caller asks from a little
before its last read. `docs/worklogs.md` says so beside the flag.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import ColumnElement
from sqlalchemy import CompoundSelect
from sqlalchemy import Select
from sqlalchemy import Text
from sqlalchemy import and_
from sqlalchemy import cast
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import aliased

from slate import models
from slate.database.base import Base
from slate.services.record_changes import HANGING
from slate.services.record_summaries import SUMMARY_COLUMNS
from slate.services.resource_change_events import WORKLOG_ROWS

Change = models.RecordChange

# The header in which a list answers the instant it narrowed to. A client that sent `changed_since`
# and reads no such header reached an API that ignored the parameter and answered every row.
CHANGED_SINCE_HEADER = 'Slate-Changed-Since'

# The columns of a worklog's row that its name is made of, which the worklog following it reads.
NAME_COLUMNS = ('record_number', 'sequence')
# The columns of a document's row that the address and kind of each of its versions are made of.
DOCUMENT_COLUMNS = ('record_number', 'name', 'kind')
# Each table that a view reads and the trail does not record, with the recorded table that every write to it is made beside.
MOVED_WITH = {
    models.CostAmount.__tablename__: models.AgentSession.__tablename__,
    models.CostMoment.__tablename__: models.AgentSession.__tablename__,
    models.SpanHourAmount.__tablename__: models.AgentSession.__tablename__,
}


@dataclass(frozen=True)
class Part:
    """One input of a view: the tables whose writes it follows, and the id of each row of the view that such a write changed."""

    tables: tuple[str, ...]
    ids: Select[Any]


def written(table: str, since: dt.datetime, columns: tuple[str, ...] = ()) -> Select[str]:
    """The key of each row of `table` written since, as the trail holds it. `columns` keeps an update only where it changed one."""
    query = select(Change.record_id).where(Change.table_name == table, Change.changed_ts >= since)
    if columns:
        query = query.where(or_(Change.operation != 'update', Change.changes.has_any(array(list(columns)))))
    return query


def written_ids(table: str, since: dt.datetime, columns: tuple[str, ...] = ()) -> Select[int]:
    """`written`, for a table keyed on one integer, so the rows are found through their primary key's index."""
    return written(table, since, columns).with_only_columns(cast(Change.record_id, BigInteger))


def hanging_part(table_name: str, parent_column: str, since: dt.datetime) -> Part:
    """The parent of each row of a hanging table written since, with the trail's key read as the table's own key type."""
    table = Base.metadata.tables[table_name]
    (key,) = table.primary_key.columns
    keys = written_ids(table_name, since) if key.type.python_type is int else written(table_name, since)
    return Part((table_name,), select(table.c[parent_column]).where(table.c[parent_column].is_not(None), key.in_(keys)))


def records_summarized_differently(since: dt.datetime) -> CompoundSelect[int]:
    """The number of each record whose summary a write changed since: its title or name, its status, or its kind."""
    selects = []
    for kind, summarized in SUMMARY_COLUMNS.items():
        model = models.KIND_MODELS[kind]
        columns = tuple(column.key for column in summarized if column is not None)
        selects.append(select(model.number).where(cast(model.id, Text).in_(written(model.__tablename__, since, columns))))
    return union(*selects)


KIND_TABLES = tuple(model.__tablename__ for model in models.KIND_MODELS.values())


def lapsed(since: dt.datetime, now: dt.datetime) -> ColumnElement[bool]:
    """A claim that ran out between `since` and `now` with no write ending it, so it reads `expired` where it read `live`."""
    return and_(models.Claim.ended_ts.is_(None), models.Claim.expires_ts >= since, models.Claim.expires_ts < now)


def worklog_parts(since: dt.datetime, now: dt.datetime) -> list[Part]:
    """Each input of a worklog's view, as the worklogs that a write to it since, or a lapse, changed."""
    worklog, span, wait, version = models.Worklog, models.WorklogSpan, models.ClaimWait, models.DocumentVersion
    claims, sessions, documents = models.Claim.__tablename__, models.AgentSession.__tablename__, models.Document.__tablename__
    followed = aliased(models.Worklog)
    # A wait lists on the worklog it began on, and its claim's worklog reads it as what the claim waits on.
    holds_wait = or_(wait.worklog_id == worklog.id, wait.claim_id == worklog.claim_id)
    in_a_worklog = version.worklog_id.is_not(None)
    return [
        Part((worklog.__tablename__,), select(worklog.id).where(worklog.id.in_(written_ids(worklog.__tablename__, since)))),
        *(hanging_part(table, column, since) for table, column in WORKLOG_ROWS.items()),
        Part((claims,), select(worklog.id).where(worklog.claim_id.in_(written_ids(claims, since)))),
        Part((wait.__tablename__,), select(worklog.id).join(wait, holds_wait).where(wait.id.in_(written_ids(wait.__tablename__, since)))),
        Part((sessions,), select(span.worklog_id).where(span.session_id.in_(written(sessions, since, ('usage_reported_ts',))))),
        Part((version.__tablename__,), select(version.worklog_id).where(in_a_worklog, version.written_ts >= since)),
        Part(
            (documents,),
            select(version.worklog_id).where(in_a_worklog, version.document_id.in_(written_ids(documents, since, DOCUMENT_COLUMNS))),
        ),
        Part(KIND_TABLES, select(worklog.id).where(worklog.record_number.in_(records_summarized_differently(since)))),
        Part(
            (worklog.__tablename__,),
            select(worklog.id)
            .join(followed, worklog.follows_id == followed.id)
            .where(followed.id.in_(written_ids(worklog.__tablename__, since, NAME_COLUMNS))),
        ),
        Part((claims,), select(worklog.id).join(models.Claim, worklog.claim_id == models.Claim.id).where(lapsed(since, now))),
    ]


def claim_parts(since: dt.datetime, now: dt.datetime) -> list[Part]:
    """Each input of a claim's view, as the claims that a write to it since, or a lapse, changed."""
    claim = models.Claim
    return [
        Part((claim.__tablename__,), select(claim.id).where(claim.id.in_(written_ids(claim.__tablename__, since)))),
        *(hanging_part(link.table, link.parent_column, since) for link in HANGING[claim.__tablename__]),
        Part(KIND_TABLES, select(claim.id).where(claim.record_number.in_(records_summarized_differently(since)))),
        Part((claim.__tablename__,), select(claim.id).where(lapsed(since, now))),
    ]


def worklogs_changed_since(since: dt.datetime, now: dt.datetime) -> CompoundSelect[int]:
    """The id of each worklog that reads differently at `now` than it did at `since`."""
    return union(*(part.ids for part in worklog_parts(since, now)))


def claims_changed_since(since: dt.datetime, now: dt.datetime) -> CompoundSelect[int]:
    """The id of each claim that reads differently at `now` than it did at `since`."""
    return union(*(part.ids for part in claim_parts(since, now)))
