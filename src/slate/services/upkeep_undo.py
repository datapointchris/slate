"""Undo an upkeep pass: write back each value it changed, where its value still holds, and name the rest.

Each trail row stamped with the pass, or with an abandoned pass that its finish credited, is undone
newest first. Where the pass updated a field, the
field is written back to its old value only where it still holds the pass's value. A later edit by
anyone then stays. Where the pass added an edge, the undo removes it, and an edge that the pass
removed returns. A fold moves its issues back, with each table that `CARRIED_BY_FOLD` marks
returned, and `undo_fold` names what stays with the target. A comment and a check verdict have no
undo, and the answer names each.

Every write the undo makes is stamped `upkeep-undo/<pass>`, so `upkeep_holds.py` holds each field it
wrote against every later pass, whatever session ran it. An undo is a person's reversal, so no
service scope reaches it.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import Table
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.database.base import Base
from slate.database.writer_settings import bind_writer_stamp
from slate.models.record_change import TOUCHED_FIELDS
from slate.models.upkeep_pass import undo_stamp
from slate.services.initiative_folds import undo_fold
from slate.services.record_changes import key_parts
from slate.services.record_changes import records_of_rows
from slate.services.stored_rows import insert_stored_row
from slate.services.upkeep_passes import PLACEMENT_FIELDS
from slate.services.upkeep_passes import dependency_numbers
from slate.services.upkeep_passes import pass_stamps
from slate.services.upkeep_passes import stamped_rows
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

# Rows whose insert or delete is the write: undo removes one the pass added, and restores one it removed.
EDGE_TABLES = frozenset({models.IssueDependency.__tablename__, models.InitiativeDependency.__tablename__, models.RecordRef.__tablename__})


def keyed(table: Table, record_id: str) -> str:
    """The row's primary key, in the order the audit trigger joined it, as JSON for `jsonb_populate_record`."""
    return json.dumps(key_parts(table.name, record_id))


def row_match(table: Table) -> str:
    """SQL matching the row `:keys` names, each key cast to its column's type."""
    return ' AND '.join(
        f't.{column.name} = (jsonb_populate_record(NULL::{table.name}, CAST(:keys AS jsonb))).{column.name}'
        for column in table.primary_key.columns
    )


def undo_update(session: Session, table: Table, row: Any, number: int | None) -> list[schemas.UndoneField]:
    fields = []
    keys = keyed(table, row.record_id)
    for field, sides in sorted(row.changes.items()):
        if field in TOUCHED_FIELDS or field in PLACEMENT_FIELDS or field not in table.c:
            continue
        found = session.execute(
            text(
                f'SELECT (to_jsonb(t) -> :field) = CAST(:new AS jsonb), to_jsonb(t) -> :field '
                f'FROM {table.name} AS t WHERE {row_match(table)}'
            ),
            {'field': field, 'new': json.dumps(sides.get('new')), 'keys': keys},
        ).first()
        common = {'number': number, 'table': table.name, 'record_id': row.record_id, 'field': field, 'pass_value': sides.get('new')}
        if found is None or not found[0]:
            fields.append(schemas.UndoneField(**common, outcome='moved_since', value_now=None if found is None else found[1]))
            continue
        touched = ''.join(f', {column} = now()' for column in TOUCHED_FIELDS if column in table.c)
        session.execute(
            text(
                f'UPDATE {table.name} AS t SET {field} = (jsonb_populate_record(NULL::{table.name}, CAST(:row AS jsonb))).{field}{touched} '
                f'WHERE {row_match(table)}'
            ),
            {'row': json.dumps({field: sides.get('old')}), 'keys': keys},
        )
        fields.append(schemas.UndoneField(**common, outcome='written_back', written_back=sides.get('old')))
    return fields


def undo_edge(session: Session, table: Table, row: Any, number: int | None) -> schemas.UndoneField:
    keys = keyed(table, row.record_id)
    present = session.execute(text(f'SELECT EXISTS (SELECT FROM {table.name} AS t WHERE {row_match(table)})'), {'keys': keys}).scalar_one()
    common = {'number': number, 'table': table.name, 'record_id': row.record_id, 'field': '*'}
    if row.operation == 'insert':
        if not present:
            return schemas.UndoneField(**common, outcome='moved_since', pass_value='added')
        session.execute(text(f'DELETE FROM {table.name} AS t WHERE {row_match(table)}'), {'keys': keys})
        return schemas.UndoneField(**common, outcome='written_back', pass_value='added', written_back='removed')
    if present:
        return schemas.UndoneField(**common, outcome='moved_since', pass_value='removed')
    insert_stored_row(session, table.name, {column: sides.get('old') for column, sides in row.changes.items()})
    return schemas.UndoneField(**common, outcome='written_back', pass_value='removed', written_back='added')


def undo(
    session: Session, pass_id: int, actor: str, now: dt.datetime, effects: WriteEffects
) -> tuple[models.UpkeepPass, list[schemas.UndoneField]]:
    upkeep = session.scalars(select(models.UpkeepPass).where(models.UpkeepPass.id == pass_id).with_for_update()).first()
    if upkeep is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f'no upkeep pass {pass_id}; `slate upkeep list` names each')
    if upkeep.state == 'open':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f'pass {pass_id} is still open; finish it, or let its lease lapse, first'
        )
    if upkeep.undone_ts is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f'pass {pass_id} was undone by {upkeep.undone_by} already')
    if upkeep.credited_to_pass_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"pass {upkeep.credited_to_pass_id}'s finish counted pass {pass_id}'s writes, "
            f'so `slate upkeep undo {upkeep.credited_to_pass_id}` reverses them',
        )
    credited = session.scalars(select(models.UpkeepPass).where(models.UpkeepPass.credited_to_pass_id == upkeep.id)).all()
    rows = list(reversed(stamped_rows(session, pass_stamps(session, upkeep))))
    # A fold's request writes nothing else, and `undo_fold` puts back every row its transaction wrote.
    folds = {row.xact_id for row in rows if row.table_name == models.InitiativeFold.__tablename__ and row.operation == 'insert'}
    rows = [row for row in rows if row.xact_id not in folds or row.table_name == models.InitiativeFold.__tablename__]
    reached = records_of_rows(session, rows)
    bind_writer_stamp(session, undo_stamp(pass_id))
    fields: list[schemas.UndoneField] = []
    for row in rows:
        numbers = dependency_numbers(session, row, reached.get(row.id, set()))
        number = numbers[0] if numbers else None
        table = Base.metadata.tables.get(row.table_name)
        if row.table_name == models.InitiativeFold.__tablename__ and row.operation == 'insert':
            fold = session.get(models.InitiativeFold, int(row.record_id))
            left = undo_fold(session, fold, actor, now) if fold is not None else ['its fold record is gone']
            fields.append(
                schemas.UndoneField(
                    number=fold.number if fold is not None else number,
                    table=row.table_name,
                    record_id=row.record_id,
                    field='*',
                    outcome='written_back',
                    written_back=left,
                )
            )
        elif table is not None and row.table_name in EDGE_TABLES:
            fields.append(undo_edge(session, table, row, number))
        elif table is not None and row.operation == 'update':
            fields.extend(undo_update(session, table, row, number))
        else:
            fields.append(schemas.UndoneField(number=number, table=row.table_name, record_id=row.record_id, field='*', outcome='no_undo'))
    for undone in fields:
        where = f'#{undone.number} ' if undone.number else ''
        match undone.outcome:
            case 'written_back':
                effects.did(WriteEffectCode.FIELD_WRITTEN_BACK, f'Wrote back {where}{undone.table} {undone.field}.', undone.number)
            case 'moved_since':
                effects.warn(
                    WriteEffectCode.FIELD_MOVED_SINCE,
                    f'Left {where}{undone.table} {undone.field}: it changed after the pass.',
                    undone.number,
                )
            case 'no_undo':
                effects.warn(WriteEffectCode.NO_UNDO, f'Left {where}{undone.table}: a {undone.table} row has no undo.', undone.number)
    for undone_pass in (upkeep, *credited):
        undone_pass.undone_ts, undone_pass.undone_by = now, actor
    session.flush()
    return upkeep, fields
