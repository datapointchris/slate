"""Each trail row as a CloudEvent on every resource it changed, which `GET /changes` answers and each commit exports.

A row changes a record where `records_of_rows` reaches it: the record's own rows and each row
hanging off it, by the rule `slate show` reads a record's changes by. A row changes a worklog where
it is the worklog's own row, or a row keyed on the worklog: a link, a redirect or a span. A span
joins no record's changes, because every hold writes several. It is still the worklog's record of
who worked in it, so a follower of the worklog reads it. A row that reaches no resource, such as a
tag's own, is no resource's event.

An event's id joins the feed's epoch, the row's id and a key that no rename changes: a record's
number, or a worklog's own id. So one row answers one id from the feed and from its commit's log
record, and the same id again after a fold renumbers its worklog. Its subject is the resource's
name as it stands, so every event of one worklog carries one name.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Text
from sqlalchemy import cast
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.database.base import Base
from slate.services.change_feed import current_epoch
from slate.services.change_feed import cursor_of
from slate.services.change_feed import in_epoch
from slate.services.record_changes import FORMER_KIND_TABLES
from slate.services.record_changes import HANGING
from slate.services.record_changes import KIND_TABLES
from slate.services.record_changes import records_of_rows
from slate.services.record_changes import with_referenced_names
from slate.services.resources import record_name
from slate.services.resources import worklog_name
from slate.services.worklog_names import worklog_names

WORKLOG_TABLE = models.Worklog.__tablename__
# Each table whose rows belong to a worklog, and its column holding the worklog's id.
WORKLOG_ROWS: dict[str, str] = {link.table: link.parent_column for link in HANGING[WORKLOG_TABLE]} | {
    models.WorklogSpan.__tablename__: 'worklog_id'
}
# Each table holding a record's own row, under every name it has had.
RECORD_OWN_TABLES = frozenset({models.Record.__tablename__, *KIND_TABLES, *FORMER_KIND_TABLES.values()})


@dataclass(frozen=True)
class ChangedResource:
    """One resource that a trail row changed: its name, its key, its record number or worklog name, and whether the row is its own.

    `key` is `records/<number>` or `worklogs/<worklog id>`, which no rename changes.
    """

    name: str
    key: str
    is_own_row: bool
    record: int | None = None
    worklog: str | None = None


def changed_resources(session: Session, rows: Sequence[models.RecordChange]) -> dict[int, list[ChangedResource]]:
    """Each row's id, with the resources it changed: each record in number order, then its worklog."""
    reached = records_of_rows(session, rows)
    worklogs = worklogs_of_rows(session, rows)
    found: dict[int, list[ChangedResource]] = {}
    for row in rows:
        own = row.table_name in RECORD_OWN_TABLES
        resources = [
            ChangedResource(record_name(number), f'records/{number}', own, record=number) for number in sorted(reached.get(row.id, ()))
        ]
        if (worklog := worklogs.get(row.id)) is not None:
            worklog_id, name = worklog
            resources.append(ChangedResource(worklog_name(name), f'worklogs/{worklog_id}', row.table_name == WORKLOG_TABLE, worklog=name))
        found[row.id] = resources
    return found


def written_value(row: models.RecordChange, column: str) -> Any:
    """What the row wrote to `column`, its new value else its old, or None where the write left the column alone."""
    sides = row.changes.get(column) or {}
    return sides.get('new', sides.get('old'))


def worklogs_of_rows(session: Session, rows: Sequence[models.RecordChange]) -> dict[int, tuple[int, str]]:
    """Each row's worklog, as its id and its name, where the row is a worklog's own or keyed on one.

    A worklog's own row is keyed on the worklog's id. An insert or a delete of a keyed row holds
    the worklog's id, and an update reads its row as it stands. The name is the worklog's as it
    stands, so a fold that renumbers a worklog renames all of its events. A deleted worklog keeps
    the name that its own row wrote.
    """
    written: dict[int, str] = {}
    ids: dict[int, int] = {}
    unread: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row.table_name == WORKLOG_TABLE:
            ids[row.id] = int(row.record_id)
            number, sequence = written_value(row, 'record_number'), written_value(row, 'sequence')
            if number is not None and sequence is not None:
                written[ids[row.id]] = f'{number}.{sequence}'
        elif (column := WORKLOG_ROWS.get(row.table_name)) is not None:
            if (worklog_id := written_value(row, column)) is not None:
                ids[row.id] = int(worklog_id)
            else:
                unread[row.table_name][row.record_id].append(row.id)
    for table_name, keyed in unread.items():
        table = Base.metadata.tables[table_name]
        (key,) = table.primary_key.columns
        current = select(cast(key, Text), table.c[WORKLOG_ROWS[table_name]]).where(cast(key, Text).in_(sorted(keyed)))
        for row_key, worklog_id in session.execute(current):
            ids.update((row_id, worklog_id) for row_id in keyed[row_key])
    names = written | worklog_names(session, set(ids.values()))
    return {row_id: (worklog_id, names[worklog_id]) for row_id, worklog_id in ids.items() if worklog_id in names}


@dataclass(frozen=True)
class ResourceChange:
    """One trail row's change to one resource in a feed epoch, with the row as the feed serves it to that resource."""

    epoch: int
    row: models.RecordChange
    resource: ChangedResource
    data: schemas.RecordChange

    @property
    def event_id(self) -> str:
        return f'{self.epoch}.{self.row.id}/{self.resource.key}'


def resource_changes(session: Session, rows: Sequence[models.RecordChange], epoch: int) -> list[ResourceChange]:
    """Each row's change to each resource it changed, in the rows' order, for rows of feed epoch `epoch`."""
    resources = changed_resources(session, rows)
    served = with_referenced_names(session, [schemas.RecordChange.model_validate(row) for row in rows])
    return [
        ResourceChange(epoch, row, resource, data.model_copy(update={'is_own_row': resource.is_own_row}))
        for row, data in zip(rows, served, strict=True)
        for resource in resources[row.id]
    ]


def named_changes(session: Session, ids: Sequence[str]) -> list[ResourceChange]:
    """Each change of the feed's current epoch that one of `ids` names, in the order of `ids`.

    An id names its epoch and its row, so only the named rows of the current epoch are read. An id
    from another epoch, of a row that is gone, or of a resource the row never changed names none.
    """
    epoch = current_epoch(session)
    named_rows = set()
    for event_id in ids:
        epoch_id, row_id = event_id.split('/', 1)[0].split('.')
        if int(epoch_id) == epoch.id:
            named_rows.add(int(row_id))
    rows = session.scalars(
        select(models.RecordChange).where(in_epoch(epoch), models.RecordChange.id.in_(named_rows)).order_by(models.RecordChange.id)
    ).all()
    found = {change.event_id: change for change in resource_changes(session, rows, epoch.id)}
    return [found[event_id] for event_id in dict.fromkeys(ids) if event_id in found]


def resource_changed_events(
    session: Session, rows: Sequence[models.RecordChange], epoch: models.FeedEpoch
) -> list[schemas.ResourceChangedEvent]:
    """Each row's event on each resource it changed, in the rows' order, each carrying the cursor after its row."""
    return [
        schemas.ResourceChangedEvent(
            id=change.event_id,
            subject=change.resource.name,
            time=change.row.changed_ts,
            feedcursor=str(cursor_of(epoch, change.row)),
            data=change.data,
        )
        for change in resource_changes(session, rows, epoch.id)
    ]
