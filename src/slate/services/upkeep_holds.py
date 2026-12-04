"""What an upkeep pass may not write: a field that a person changed after a pass, and a record held by another holder's claim.

A person's write is one whose trail row carries no session id, no stamp, and an actor that is not a
service client. Where a person writes a field after a pass wrote it, every later write by a pass to
that field is refused. The same holds where `slate upkeep undo` wrote it back, whatever session ran
the undo, because an undo is a person's reversal. Until someone reverts a field, it stays open, so
a filing's insert holds nothing. An edge's row, or a check's, holds as one field, `*`.

A live claim on a record, or on the initiative whose plan holds it, holds the record against every
pass write, unless the writing session holds that claim itself. A worker then never sees its issue
canceled, or its paths rewritten, mid-build. The claims are read when the pass admits the write,
so a free filing placed into a claimed plan is not held. An edge holds only the record that waits.

The check runs as a stamped session commits. It reads the trail rows that the transaction wrote
under the pass, so an ORM write, a Core statement and raw SQL each meet it. A refusal answers 409 and
names the field and the person's write, or the claim, and the transaction rolls back.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.config import get_settings
from slate.database.writer_settings import STAMP
from slate.database.writer_settings import writing_session
from slate.models.record_change import TOUCHED_FIELDS
from slate.models.upkeep_pass import PASS_STAMP
from slate.models.upkeep_pass import UNDO_STAMP
from slate.services.held_plans import holding_claims
from slate.services.record_changes import records_of_rows

Change = models.RecordChange

# The field that stands for a whole row, where an insert or a delete writes it.
WHOLE_ROW = '*'
# The session key holding the claims read when a pass admitted the request's writes.
CLAIMS_AT_ADMISSION = 'upkeep_claims_at_admission'
# An edge changes only the record that waits, so a claim on what it waits on never holds it.
WAITED_ON = frozenset(
    {
        (models.IssueDependency.__tablename__, 'depends_on_id'),
        (models.InitiativeDependency.__tablename__, 'depends_on_number'),
    }
)


def person_write() -> ColumnElement[bool]:
    """Whether a person wrote the row themselves: no session, no stamp, and an actor that is not a service client."""
    prefix = get_settings().oidc.service_client_id_prefix
    return and_(Change.session_id.is_(None), Change.job_run_id.is_(None), Change.actor.is_not(None), Change.actor.not_like(f'{prefix}%'))


def reversal_or_pass() -> ColumnElement[bool]:
    return or_(Change.job_run_id.like(f'{PASS_STAMP}%'), Change.job_run_id.like(f'{UNDO_STAMP}%'), person_write())


@dataclass(frozen=True)
class FieldHold:
    """Who wrote a field after a pass did, and when."""

    table: str
    record_id: str
    field: str
    written_by: str
    written_ts: dt.datetime
    by_undo: bool


def fields_written(row: Any) -> set[str]:
    written = set(row.changes) - TOUCHED_FIELDS
    if row.operation != 'update':
        written.add(WHOLE_ROW)
    return written


def held_fields(session: Session, rows: Iterable[tuple[str, str]]) -> dict[tuple[str, str], dict[str, FieldHold]]:
    """Each held field of each `(table, record_id)` row: one a pass wrote, then a person or an undo wrote after it."""
    rows = list(rows)
    if not rows:
        return {}
    by_row = [and_(Change.table_name == table, Change.record_id == record_id) for table, record_id in rows]
    trail = session.execute(
        select(
            Change.id,
            Change.table_name,
            Change.record_id,
            Change.operation,
            Change.changes,
            Change.actor,
            Change.job_run_id,
            Change.changed_ts,
        )
        .where(or_(*by_row), reversal_or_pass())
        .order_by(Change.id)
    ).all()
    passed: dict[tuple[str, str], set[str]] = {}
    held: dict[tuple[str, str], dict[str, FieldHold]] = {}
    for row in trail:
        key = (row.table_name, row.record_id)
        written = fields_written(row)
        if row.job_run_id is not None and row.job_run_id.startswith(PASS_STAMP):
            passed.setdefault(key, set()).update(written)
            continue
        by_undo = row.job_run_id is not None and row.job_run_id.startswith(UNDO_STAMP)
        for field in written & passed.get(key, set()):
            held.setdefault(key, {})[field] = FieldHold(row.table_name, row.record_id, field, row.actor or '', row.changed_ts, by_undo)
    return held


def note_claims_at_admission(session: Session, now: dt.datetime) -> None:
    """Keep the claims holding each record as a pass admits a request, which the commit's check reads."""
    session.info[CLAIMS_AT_ADMISSION] = holding_claims(session, now)


def refuse_held(session: Session, rows: Sequence[Any], pass_stamp: str) -> None:
    """Refuse the commit where a pass wrote a held field, or a record held by another holder's claim."""
    reached = records_of_rows(session, rows, WAITED_ON)
    claims: dict[int, models.Claim] = session.info.get(CLAIMS_AT_ADMISSION, {})
    mine = writing_session()
    for row in rows:
        for number in sorted(reached[row.id]):
            claim = claims.get(number)
            if claim is None or (mine is not None and claim.session == mine):
                continue
            through = '' if claim.record_number == number else f" through initiative #{claim.record_number}'s plan"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    'message': f'#{number} is held by {claim.holder}{through} until {claim.expires_ts:%Y-%m-%d %H:%M %Z}, '
                    f'so upkeep pass {pass_stamp.removeprefix(PASS_STAMP)} leaves it until the claim ends',
                    'code': 'upkeep_held_by_claim',
                    'record': number,
                },
            )
    holds = held_fields(session, {(row.table_name, row.record_id) for row in rows})
    for row in rows:
        for field in sorted(fields_written(row) & holds.get((row.table_name, row.record_id), {}).keys()):
            hold = holds[(row.table_name, row.record_id)][field]
            how = 'wrote it back in an undo' if hold.by_undo else 'changed it'
            record = min(reached[row.id], default=None)
            named = f'#{record} {row.table_name}' if record is not None else f'{row.table_name} {row.record_id}'
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    'message': f'{named} {field} is held: {hold.written_by} {how} at {hold.written_ts:%Y-%m-%d %H:%M %Z}, '
                    'after an upkeep pass wrote it, so upkeep leaves it',
                    'code': 'upkeep_held_by_person',
                    'record': record,
                    'table': row.table_name,
                    'field': field,
                },
            )


@event.listens_for(Session, 'before_commit')
def refuse_held_upkeep_writes(session: Session) -> None:
    stamp = session.info.get(STAMP)
    if stamp is None or not stamp.startswith(PASS_STAMP):
        return
    session.flush()
    rows = session.scalars(
        select(Change).where(Change.xact_id == func.pg_current_xact_id_if_assigned(), Change.job_run_id == stamp).order_by(Change.id)
    ).all()
    if rows:
        refuse_held(session, rows, stamp)
