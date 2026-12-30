"""One record's changes: every audit row on the record, on each kind row that held its `id`, and on each row hanging off it.

A number a fold retired leads to the record that took its rows, so its `records` row and its idea's
rows count as the record's own, and the rows that hung off it are found from them.

A row hangs off a record when single-column `ON DELETE CASCADE` foreign keys lead to it from the
record, through any number of rows: a claim on the record's number, then a wait on that claim.
Deleting the record deletes it, so it is part of the record. The schema's foreign keys are the
list, so a table added later is read with no change here.

The audit trigger stores only the columns an update changed, so the update ending a claim names no
record. An insert or a delete holds the whole row. So a row hanging off a record is found by the
parent its insert or its delete names, and every write to that row is then read by its own key.
Audit rows imported with another tracker's rows are found the same way, under the table names they
were written with. A dropped table a kind's rows lived in, and the placements kept beside it, are
linked here by hand, because no foreign key leads to them. So are an initiative's fold and a
number's redirect, which name their records in columns no foreign key cascades from.

`records_of_rows` walks the same links the other way. It answers which records a trail row is part
of, so an upkeep pass settles its findings, and its holds refuse its writes, by the same rule that
`slate show` reads a record's changes by.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import Text
from sqlalchemy import and_
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.database.base import Base
from slate.models.record_change import KNOWN_BY
from slate.models.record_change import RECORDED
from slate.services.row_limit import apply_row_limit

Change = models.RecordChange

# Each is a session joining or leaving a worklog, which every hold and resume writes several of.
LEFT_OUT = frozenset({models.WorklogSpan.__tablename__})

# Comments lived on issues alone before documents arrived, in a table no model maps now. History
# written then, or imported from a tracker on that schema, keys each comment by its own id there.
ISSUE_COMMENTS = 'issue_comments'


@dataclass(frozen=True)
class Hanging:
    """A table whose rows hang off a parent, the column in each naming the parent, and whether that key is an integer."""

    table: str
    parent_column: str
    key_is_int: bool


# Pursuits were held as directions, and each kept its id when a migration copied it across. The
# writes made then stay in the audit trail under the old tables' names: a pursuit's own in
# `directions`, and each placement in `record_directions`, which hangs off both records.
# An idea's refs were held in `idea_evidence`, keyed on the idea's id, and its writes stay in the
# audit trail under that name.
FORMER_KIND_TABLES = {models.Pursuit.__tablename__: 'directions'}
FORMER_LINKS = (
    (models.Record.__tablename__, Hanging('record_directions', 'record_number', key_is_int=True)),
    ('directions', Hanging('record_directions', 'direction_id', key_is_int=False)),
    (models.Idea.__tablename__, Hanging('idea_evidence', 'idea_id', key_is_int=False)),
)
# A fold names the initiative it retired and the one it went into, and a redirect the number it
# retired. A retired number keeps no `records` row, so no foreign key leads from it. An artifact's
# key onto its record refuses the record's delete rather than cascading, as `models/artifact.py` says.
LINKED_BY_HAND = (
    (models.Record.__tablename__, Hanging(models.InitiativeFold.__tablename__, 'number', key_is_int=True)),
    (models.Record.__tablename__, Hanging(models.InitiativeFold.__tablename__, 'into_number', key_is_int=True)),
    (models.Record.__tablename__, Hanging(models.RecordRedirect.__tablename__, 'number', key_is_int=True)),
    (models.Record.__tablename__, Hanging(models.Artifact.__tablename__, 'record_number', key_is_int=True)),
)


def hanging_tables() -> dict[str, tuple[Hanging, ...]]:
    """Each audited table's children: the tables whose single-column cascading key names its primary key."""
    children: dict[str, list[Hanging]] = defaultdict(list)
    for table in Base.metadata.sorted_tables:
        if not table.info.get(RECORDED, True) or table.name in LEFT_OUT:
            continue
        for constraint in table.foreign_key_constraints:
            if constraint.ondelete != 'CASCADE' or len(constraint.elements) != 1:
                continue
            (key,) = constraint.elements
            parent = key.column.table
            if list(parent.primary_key.columns) == [key.column]:
                children[parent.name].append(Hanging(table.name, key.parent.name, key.column.type.python_type is int))
    children[models.Issue.__tablename__].append(Hanging(ISSUE_COMMENTS, 'issue_id', key_is_int=False))
    for parent_table, link in (*FORMER_LINKS, *LINKED_BY_HAND):
        if link not in children[parent_table]:
            children[parent_table].append(link)
    return {parent: tuple(links) for parent, links in children.items()}


HANGING = hanging_tables()
KIND_TABLES = {model.__tablename__: model for model in models.KIND_MODELS.values()}


def owning_links() -> dict[str, tuple[tuple[str, str], ...]]:
    """Each hanging table's parents: the parent's table, and the column in the hanging table holding the parent's key."""
    owners: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for parent, links in HANGING.items():
        for link in links:
            owners[link.table].append((parent, link.parent_column))
    return {table: tuple(links) for table, links in owners.items()}


OWNERS = owning_links()

type Node = tuple[str, str]


def records_of_rows(session: Session, rows: Sequence[Any], unfollowed: Collection[tuple[str, str]] = ()) -> dict[int, set[int]]:
    """Each trail row's id, with the numbers of the records that hold the row: its own record, or each that its links reach.

    `unfollowed` names links to skip, as `(table, column)`, such as an edge's `depends_on_id`. Each
    parent's key comes from the row's key, else from its trail rows, else from the row as it is now.
    """
    written: dict[Node, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        written[(row.table_name, row.record_id)].append(row.changes)
    parents: dict[Node, set[Node]] = {}
    level = set(written)
    seen = set(level)
    while level:
        found = parents_of(session, [node for node in level if node[0] in OWNERS], written, unfollowed)
        parents.update(found)
        level = set().union(*found.values()) - seen
        seen |= level
    own = record_numbers(session, seen, written)
    memo: dict[Node, set[int]] = {}

    def numbers(node: Node) -> set[int]:
        if node not in memo:
            memo[node] = set(own.get(node, set()))
            for parent in parents.get(node, set()):
                memo[node] |= numbers(parent)
        return memo[node]

    return {row.id: numbers((row.table_name, row.record_id)) for row in rows}


def key_parts(table: str, key: str) -> dict[str, str]:
    """A row's key as the audit trigger joins it, split back into its columns. A comma in the last column's value stays."""
    columns = [column.name for column in Base.metadata.tables[table].primary_key.columns]
    return dict(zip(columns, key.split(',', len(columns) - 1), strict=False))


def trail_key(table: str, row: Mapping[Any, Any]) -> str:
    """A row's key as the audit trigger joins it, from the row's primary key columns."""
    return ','.join(str(row[column.name]) for column in Base.metadata.tables[table].primary_key.columns)


def parents_of(
    session: Session, nodes: list[Node], written: dict[Node, list[dict[str, Any]]], unfollowed: Collection[tuple[str, str]]
) -> dict[Node, set[Node]]:
    """Each hanging row's parent rows, read from its key, from what its trail rows wrote, else from the row as it stands."""
    found: dict[Node, set[Node]] = {}
    unread: dict[str, set[str]] = defaultdict(set)
    for table, key in nodes:
        parts = key_parts(table, key)
        values: dict[str, set[str]] = defaultdict(set)
        for changes in written.get((table, key), []):
            for column, sides in changes.items():
                values[column].update(str(value) for value in sides.values() if value is not None)
        found[(table, key)] = set()
        for parent, column in OWNERS[table]:
            if (table, column) in unfollowed:
                continue
            if column in parts:
                found[(table, key)].add((parent, parts[column]))
            elif values.get(column):
                found[(table, key)].update((parent, value) for value in values[column])
            else:
                unread[table].add(key)
    for table, keys in unread.items():
        source = Base.metadata.tables[table]
        key_text = func.concat_ws(',', *(cast(column, Text) for column in source.primary_key.columns)).label('key')
        links = [(parent, column) for parent, column in OWNERS[table] if (table, column) not in unfollowed]
        for row in session.execute(select(key_text, *(source.c[column] for _, column in links)).where(key_text.in_(sorted(keys)))):
            found.setdefault((table, row.key), set()).update(
                (parent, str(value)) for (parent, _), value in zip(links, row[1:], strict=True) if value is not None
            )
    return found


def record_numbers(session: Session, nodes: set[Node], written: dict[Node, list[dict[str, Any]]]) -> dict[Node, set[int]]:
    """The number of each `records` row and each kind row among `nodes`. A deleted kind row's number is read from its delete."""
    found: dict[Node, set[int]] = {}
    kind_keys: dict[str, set[str]] = defaultdict(set)
    for table, key in nodes:
        if table == models.Record.__tablename__:
            found[(table, key)] = {int(key)}
        elif table in KIND_TABLES:
            kind_keys[table].add(key)
    for table, keys in kind_keys.items():
        model = KIND_TABLES[table]
        current = {
            str(id_): number
            for id_, number in session.execute(select(model.id, model.number).where(model.id.in_([UUID(key) for key in keys])))
        }
        for key in keys:
            if (number := current.get(key)) is not None:
                found[(table, key)] = {number}
                continue
            deleted = (changes.get('number') or {} for changes in written.get((table, key), []))
            values = chain.from_iterable(sides.values() for sides in deleted)
            found[(table, key)] = {int(value) for value in values if value is not None}
    return found


def record_changes(session: Session, record: models.Record, limit: int | None) -> list[schemas.RecordChange]:
    """Every write to `record` and to each row hanging off it, newest first, the latest `limit` of them."""
    kind_model = models.KIND_MODELS[record.kind]
    record_id = str(session.scalars(select(kind_model.id).where(kind_model.number == record.number)).one())
    own = {(models.Record.__tablename__, str(record.number)), (kind_model.__tablename__, record_id)} | former_kind_rows(session, record_id)
    if (former := FORMER_KIND_TABLES.get(kind_model.__tablename__)) is not None:
        own.add((former, record_id))
    own |= redirected_rows(session, record.number)
    written = set(own)
    found = own
    while found:
        parents: list[tuple[Hanging, int | str]] = []
        for table, key in found:
            parents.extend((link, int(key) if link.key_is_int else key) for link in HANGING.get(table, ()))
        found = set(rows_naming(session, parents)) - written
        written |= found

    keys_by_table: dict[str, set[str]] = defaultdict(set)
    for table, key in written:
        keys_by_table[table].add(key)
    rows: list[ColumnElement[bool]] = [
        and_(Change.table_name == table, Change.record_id.in_(sorted(keys))) for table, keys in keys_by_table.items()
    ]
    query = select(Change).where(or_(*rows)).order_by(Change.changed_ts.desc(), Change.id.desc())
    changes = [
        schemas.RecordChange.model_validate(row).model_copy(update={'is_own_row': (row.table_name, row.record_id) in own})
        for row in session.scalars(apply_row_limit(query, limit))
    ]
    return with_referenced_names(session, changes)


def redirected_rows(session: Session, number: int) -> set[tuple[str, str]]:
    """The `records` row and the kind rows of each retired number leading to `number`, so a fold target reads the folded idea's writes.

    The rows that hung off the retired number moved here, and their inserts name the retired number,
    so the walk from its `records` row finds them.
    """
    rows: set[tuple[str, str]] = set()
    redirects = select(models.RecordRedirect.number, models.RecordRedirect.former_id).where(models.RecordRedirect.to_number == number)
    for retired, former_id in session.execute(redirects):
        rows |= {(models.Record.__tablename__, str(retired))} | former_kind_rows(session, str(former_id))
    return rows


def former_kind_rows(session: Session, record_id: str) -> set[tuple[str, str]]:
    """Each kind table that holds or held a row under `record_id`. A promoted record's `ideas` row is among them."""
    tables = [model.__tablename__ for model in models.KIND_MODELS.values()]
    held = session.scalars(select(Change.table_name).distinct().where(Change.table_name.in_(tables), Change.record_id == record_id))
    return {(table, record_id) for table in held}


@dataclass(frozen=True)
class KnownBy:
    """A table whose rows a person knows by a name, and its columns holding each row's key and that name."""

    table: str
    key: str
    name: str


def references_known_by_name() -> dict[tuple[str, str], KnownBy]:
    """Each column holding the key of a row in a table `KNOWN_BY` marks, by its own table and name."""
    known: dict[tuple[str, str], KnownBy] = {}
    for table in Base.metadata.sorted_tables:
        for constraint in table.foreign_key_constraints:
            if len(constraint.elements) != 1:
                continue
            (key,) = constraint.elements
            referenced = key.column.table
            if (name := referenced.info.get(KNOWN_BY)) is not None:
                known[(table.name, key.parent.name)] = KnownBy(referenced.name, key.column.name, name)
    return known


# A pursuit kept its id, so a placement made as a direction names the pursuit by it.
FORMER_REFERENCES = {('record_directions', 'direction_id'): KnownBy(models.Pursuit.__tablename__, 'id', 'name')}
REFERENCES = references_known_by_name() | FORMER_REFERENCES


def with_referenced_names(session: Session, changes: list[schemas.RecordChange]) -> list[schemas.RecordChange]:
    """Each change with the name of every row it holds the key of, where `KNOWN_BY` says a person knows that row by name."""
    wanted: dict[KnownBy, set[Any]] = defaultdict(set)
    for change in changes:
        for column, sides in change.changes.items():
            if (known := REFERENCES.get((change.table_name, column))) is not None:
                wanted[known].update(value for value in sides.values() if value is not None)
    names: dict[tuple[str, str], str] = {}
    for known, keys in wanted.items():
        table = Base.metadata.tables[known.table]
        current = select(table.c[known.key], table.c[known.name]).where(table.c[known.key].in_(sorted(keys)))
        names.update(((known.table, str(key)), name) for key, name in session.execute(current))
        if gone := sorted(str(key) for key in keys if (known.table, str(key)) not in names):
            deleted = select(Change.record_id, Change.changes[known.name]['old'].astext).where(
                Change.table_name == known.table, Change.operation == 'delete', Change.record_id.in_(gone)
            )
            names.update(((known.table, key), name) for key, name in session.execute(deleted))

    def named(change: schemas.RecordChange) -> dict[str, dict[str, str]]:
        found: dict[str, dict[str, str]] = {}
        for column, sides in change.changes.items():
            if (known := REFERENCES.get((change.table_name, column))) is None:
                continue
            sided = {side: names[(known.table, str(value))] for side, value in sides.items() if (known.table, str(value)) in names}
            if sided:
                found[column] = sided
        return found

    return [change.model_copy(update={'referenced_names': named(change)}) for change in changes]


def names(column: str, key: int | str, side: str) -> ColumnElement[bool]:
    """Whether a write's `side`, `old` or `new`, holds `key` in `column`."""
    return Change.changes.contains({column: {side: key}})


def rows_naming(session: Session, parents: list[tuple[Hanging, int | str]]) -> list[tuple[str, str]]:
    """The table and key of each row whose insert or delete names one of `parents`.

    Each parent is tested once over every table naming it in the same column. Each containment test
    is its own scan of `idx_audit_trail_whole_rows`, so fewer tests keep Postgres on the index.
    """
    if not parents:
        return []
    tables_naming: dict[tuple[str, int | str], list[str]] = defaultdict(list)
    for link, key in parents:
        tables_naming[(link.parent_column, key)].append(link.table)
    named = (
        and_(or_(names(column, key, 'new'), names(column, key, 'old')), Change.table_name.in_(tables))
        for (column, key), tables in tables_naming.items()
    )
    found = session.execute(select(Change.table_name, Change.record_id).distinct().where(Change.operation != 'update', or_(*named)))
    return [(table, key) for table, key in found]
