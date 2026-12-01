"""A row kept as JSON, and put back later.

A fold keeps the rows it deletes, and the audit trail keeps an edge's row when it is removed. An
undo inserts each again, often weeks later, after migrations have added columns. So the insert
names only the copy's columns that the table still has. A column added since then takes its
default, as it would for a new row.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from slate.database.base import Base


def row_as_json(session: Session, table: str, column: str, value: Any) -> dict[str, Any]:
    return session.execute(text(f'SELECT to_jsonb(t) FROM {table} AS t WHERE t.{column} = :value'), {'value': value}).scalar_one()


def insert_stored_row(session: Session, table: str, row: dict[str, Any]) -> None:
    columns = ', '.join(column.name for column in Base.metadata.tables[table].columns if column.name in row)
    session.execute(
        text(f'INSERT INTO {table} ({columns}) SELECT {columns} FROM jsonb_populate_record(NULL::{table}, CAST(:row AS jsonb))'),
        {'row': json.dumps(row)},
    )
