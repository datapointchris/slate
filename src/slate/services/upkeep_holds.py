"""What an upkeep pass may not write: a field that a person changed after a pass, and a record held by another holder's claim.

A person's write is one whose trail row carries no session id, no stamp, and an actor that is not a
service client. Where a person writes a field after a pass wrote it, every later write by a pass to
that field is refused. The same holds where `slate upkeep undo` wrote it back, whatever session ran
the undo, because an undo is a person's reversal. Until someone reverts a field, it stays open, so
a filing's insert holds nothing. An edge's row, or a check's, holds as one field, `*`.

A live claim on a record, or on the initiative whose plan holds it, holds the record against every
pass write, unless the writing session holds that claim itself. A worker then never sees its issue
canceled, or its paths rewritten, mid-build.

The check runs before each flush of a session that `bind_writer_stamp` stamped with a pass, so every
ORM write path meets it. A refusal answers 409 and names the field and the person's write, or the
claim.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import event
from sqlalchemy import inspect
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import UOWTransaction

from slate import models
from slate.config import get_settings
from slate.models.record_change import STAMP
from slate.models.record_change import writing_session
from slate.models.upkeep_pass import PASS_STAMP
from slate.models.upkeep_pass import UNDO_STAMP
from slate.services.claim_views import live_claims_on_every_record
from slate.services.held_plans import held_plans

Change = models.RecordChange

# The field that stands for a whole row, where an insert or a delete writes it.
WHOLE_ROW = '*'
# Every write moves these, so a person never reverts one.
UNHELD_FIELDS = frozenset({'updated_ts'})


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
    written = set(row.changes) - UNHELD_FIELDS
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


def record_key(target: Any) -> str:
    """A row's key as the audit trigger writes it: its primary key's columns in order, joined by commas."""
    identity = inspect(target).mapper.primary_key_from_instance(target)
    return ','.join(str(value) for value in identity)


def changed_columns(target: Any) -> set[str]:
    """Each column of `target`'s own table that the pending flush changes."""
    state = inspect(target)
    table = state.mapper.local_table
    changed: set[str] = set()
    for attribute in state.mapper.column_attrs:
        column = attribute.columns[0]
        if column.table is not table:
            continue
        if state.attrs[attribute.key].history.has_changes():
            changed.add(column.name)
    return changed


def record_number_of(session: Session, target: Any) -> int | None:
    """The record that owns a written row, which is what a claim holds."""
    if isinstance(target, models.Record | models.Issue | models.Initiative | models.Idea | models.Pursuit):
        return target.number
    if isinstance(target, models.IssueDependency):
        return session.scalar(select(models.Issue.number).where(models.Issue.id == target.issue_id))
    if isinstance(target, models.InitiativeDependency):
        return session.scalar(select(models.Initiative.number).where(models.Initiative.id == target.initiative_id))
    return getattr(target, 'record_number', None)


def refuse_held(session: Session, targets: list[tuple[Any, set[str], bool]], pass_stamp: str) -> None:
    """Refuse the flush where a pass would write a held field, or a record held by another holder's claim."""
    now = dt.datetime.now(dt.UTC)
    held = live_claims_on_every_record(session, now)
    plans = held_plans(session, held)
    mine = writing_session()
    for target, _, created in targets:
        if created and isinstance(target, models.Record | models.Issue | models.Initiative | models.Idea):
            continue
        number = record_number_of(session, target)
        if number is None:
            continue
        claim = held.get(number) or plans.get(number)
        if claim is not None and (mine is None or claim.session != mine):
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
    keyed = [(target, target.__table__.name, record_key(target), fields) for target, fields, created in targets if not created or fields]
    holds = held_fields(session, ((table, key) for _, table, key, _ in keyed))
    for target, table, key, fields in keyed:
        for field in sorted(fields & holds.get((table, key), {}).keys()):
            hold = holds[(table, key)][field]
            how = 'wrote it back in an undo' if hold.by_undo else 'changed it'
            number = record_number_of(session, target)
            named = f'#{number} {table}' if number is not None else f'{table} {key}'
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    'message': f'{named} {field} is held: {hold.written_by} {how} at {hold.written_ts:%Y-%m-%d %H:%M %Z}, '
                    'after an upkeep pass wrote it, so upkeep leaves it',
                    'code': 'upkeep_held_by_person',
                    'record': number,
                    'table': table,
                    'field': field,
                },
            )


@event.listens_for(Session, 'before_flush')
def refuse_held_upkeep_writes(session: Session, _context: UOWTransaction, _instances: object) -> None:
    stamp = session.info.get(STAMP)
    if stamp is None or not stamp.startswith(PASS_STAMP):
        return
    targets: list[tuple[Any, set[str], bool]] = []
    for target in session.new:
        if hasattr(target, '__table__'):
            targets.append((target, {WHOLE_ROW}, True))
    for target in session.dirty:
        if hasattr(target, '__table__') and (fields := changed_columns(target) - UNHELD_FIELDS):
            targets.append((target, fields, False))
    for target in session.deleted:
        if hasattr(target, '__table__'):
            targets.append((target, {WHOLE_ROW}, False))
    if targets:
        refuse_held(session, targets, stamp)
