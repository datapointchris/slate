"""Which worklogs and claims read differently than they did at a time, so a reader that keeps a copy asks for those alone.

A worklog's row and a claim's are derived on each read from several tables, and neither stores
when it last changed. The audit trail holds every write to each of those tables with its
`changed_ts`, so the trail rows written since the time name the rows that moved.
`worklogs_changed_since` holds one select for each part that `worklog_view` reads, and
`claims_changed_since` one for each part that `claim_view` reads. A part added to either view gets
a select here, or a write to it moves no row.

A cost amount is written beside its session's audited `usage_reported_ts`, so a report reaches each
worklog that the session has a span in. A claim that lapses writes nothing, so each unended claim
whose expiry passed since the time is added from its `expires_ts`.

`changed_ts` is when the writing transaction began. A transaction can begin before the time and
commit after the caller's last read, and its write is then left out. So a caller asks from a little
before its last read. `docs/worklogs.md` says so beside the flag.
"""

from __future__ import annotations

import datetime as dt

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

Change = models.RecordChange

# The columns of a kind's row that a record's summary reads, beside the insert that gives it its kind.
SUMMARY_COLUMNS = ('title', 'name', 'status')
# The columns of a worklog's row that its name is made of, which the worklog following it and its claim each read.
NAME_COLUMNS = ('record_number', 'sequence')


def written(table: str, since: dt.datetime, columns: tuple[str, ...] = ()) -> Select[str]:
    """The key of each row of `table` written since, as the trail holds it. `columns` keeps an update only where it changed one."""
    query = select(Change.record_id).where(Change.table_name == table, Change.changed_ts >= since)
    if columns:
        query = query.where(or_(Change.operation != 'update', Change.changes.has_any(array(list(columns)))))
    return query


def written_ids(table: str, since: dt.datetime, columns: tuple[str, ...] = ()) -> Select[int]:
    """`written`, for a table keyed on one integer, so the rows are found through their primary key's index."""
    query = written(table, since, columns)
    return query.with_only_columns(cast(Change.record_id, BigInteger))


def records_summarized_differently(since: dt.datetime) -> CompoundSelect[int]:
    """The number of each record whose summary a write changed since: its title or name, its status, or its kind."""
    return union(
        *(
            select(model.number).where(cast(model.id, Text).in_(written(model.__tablename__, since, SUMMARY_COLUMNS)))
            for model in models.KIND_MODELS.values()
        )
    )


def lapsed(since: dt.datetime, now: dt.datetime) -> ColumnElement[bool]:
    """A claim that ran out between `since` and `now` with no write ending it, so it reads `expired` where it read `live`."""
    return and_(models.Claim.ended_ts.is_(None), models.Claim.expires_ts >= since, models.Claim.expires_ts < now)


def worklogs_changed_since(since: dt.datetime, now: dt.datetime) -> CompoundSelect[int]:
    """The id of each worklog that reads differently at `now` than it did at `since`."""
    worklog, span, link, wait = models.Worklog, models.WorklogSpan, models.WorklogLink, models.ClaimWait
    followed = aliased(models.Worklog)
    # A wait lists on the worklog it began on, and its claim's worklog reads it as what the claim waits on.
    holds_wait = or_(wait.worklog_id == worklog.id, wait.claim_id == worklog.claim_id)
    parts = (
        select(worklog.id).where(worklog.id.in_(written_ids(worklog.__tablename__, since))),
        select(span.worklog_id).where(span.id.in_(written_ids(span.__tablename__, since))),
        select(link.worklog_id).where(link.id.in_(written_ids(link.__tablename__, since))),
        select(models.WorklogRedirect.worklog_id).where(
            models.WorklogRedirect.name.in_(written(models.WorklogRedirect.__tablename__, since))
        ),
        select(worklog.id).where(worklog.claim_id.in_(written_ids(models.Claim.__tablename__, since))),
        select(worklog.id).join(wait, holds_wait).where(wait.id.in_(written_ids(wait.__tablename__, since))),
        select(span.worklog_id).where(span.session_id.in_(written(models.AgentSession.__tablename__, since, ('usage_reported_ts',)))),
        select(models.DocumentVersion.worklog_id).where(
            models.DocumentVersion.worklog_id.is_not(None), models.DocumentVersion.written_ts >= since
        ),
        select(worklog.id).where(worklog.record_number.in_(records_summarized_differently(since))),
        select(worklog.id)
        .join(followed, worklog.follows_id == followed.id)
        .where(followed.id.in_(written_ids(worklog.__tablename__, since, NAME_COLUMNS))),
        select(worklog.id).join(models.Claim, worklog.claim_id == models.Claim.id).where(lapsed(since, now)),
    )
    return union(*parts)


def claims_changed_since(since: dt.datetime, now: dt.datetime) -> CompoundSelect[int]:
    """The id of each claim that reads differently at `now` than it did at `since`."""
    claim, wait, worklog = models.Claim, models.ClaimWait, models.Worklog
    parts = (
        select(claim.id).where(claim.id.in_(written_ids(claim.__tablename__, since))),
        select(wait.claim_id).where(wait.id.in_(written_ids(wait.__tablename__, since))),
        select(worklog.claim_id).where(
            worklog.claim_id.is_not(None), worklog.id.in_(written_ids(worklog.__tablename__, since, ('claim_id', *NAME_COLUMNS)))
        ),
        select(claim.id).where(claim.record_number.in_(records_summarized_differently(since))),
        select(claim.id).where(lapsed(since, now)),
    )
    return union(*parts)
