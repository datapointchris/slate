"""Every write to a slate table leaves a row in `audit_trail`, naming who made it.

A row trigger on each table writes the entry, so every path that reaches the database is audited:
the ORM, a Core statement, raw SQL, and an `ON DELETE` action Postgres takes itself. The trigger
reads who is writing from the transaction-local `audit.*` settings `set_writer_settings` sets,
which `name_the_writer` calls each time a session begins a transaction. The API binds the caller's actor to the session where it resolves
the caller: a person's username, else their `sub`, or a service client's id. `request_id` comes from structlog's context,
where the request middleware binds it. `session_id` is the agent session the request names in its
`fleet.session.id` baggage member, so a session's write stays apart from its person's under one
login. `job_run_id` is the upkeep pass that `bind_writer_stamp` names, as `upkeep/<id>`, or the
undo of one, as `upkeep-undo/<id>`. Elsewhere it is the run a batch job binds in structlog's
context. `traceparent` and `baggage` are the span writing and its baggage, so a reader of the
change can follow it to the trace that made it.
`xact_id` is the writing transaction's id, which `GET /changes` reads under a watermark, so a row
that commits late is still served in commit order. `docs/change-feed.md` says why.
`flow_id` is the write's flow, which `tracing/writer_flow.py` resolves once per database session,
and so once per request. Every row the write creates that keeps its writer's flow reads the same
setting through `WRITERS_FLOW`.

A table opts out with `'info': {'record_changes': False}` in its `__table_args__`, and a column
with the same key in its `info`. Once the migrations reach head, `declare_audit_trail` writes
those declarations into `audit_trail_tables`, and `audit_trail_reconcile()` attaches or drops each
table's trigger to match. So a migration creating a table writes no trigger of its own.
"""

import datetime as dt
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import structlog
from opentelemetry import baggage
from opentelemetry import propagate
from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import Connection
from sqlalchemy import DateTime
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Text
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.dialects.postgresql.base import ischema_names as postgresql_types
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import Session
from sqlalchemy.orm import SessionTransaction
from sqlalchemy.orm import mapped_column
from sqlalchemy.types import UserDefinedType

from slate.database.base import Base
from slate.tracing.writer_flow import SESSION_ID_MEMBER
from slate.tracing.writer_flow import writers_flow

RECORDED = 'record_changes'
ACTOR = 'record_changes_actor'
FLOW = 'record_changes_flow'
# The server default of a `flow_id` column that keeps its writer's flow.
WRITERS_FLOW = text("nullif(current_setting('audit.flow_id', true), '')")
# The session key naming what stamps a write's `job_run_id`, which `bind_writer_stamp` sets.
STAMP = 'record_changes_stamp'
# Every write moves these. So a row changing nothing else touched its record without writing it,
# and no person reverts one.
TOUCHED_FIELDS = frozenset({'updated_ts'})
# A table's `info` key naming the column a person knows its rows by, as a tag by its name. A change
# to a row holding one of its keys reads that name beside the key.
KNOWN_BY = 'record_changes_known_by'


class Xid8(UserDefinedType[str]):
    """PostgreSQL's 64-bit transaction id, which never wraps. psycopg reads it as text."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return 'xid8'


# Reflection, as `alembic check` runs it, then reads the column back as this type rather than warning.
postgresql_types['xid8'] = Xid8


class RecordChange(Base):
    """One write to one row of any table, and who made it.

    `changes` maps each column the write touched to `{"old": ..., "new": ...}`. An insert carries no
    `old`, and a delete no `new`. So an insert or a delete holds the whole row, and only those name
    the row's parent: a claim's `record_number`, a version's `document_id`.
    """

    __tablename__ = 'audit_trail'
    __table_args__ = (
        CheckConstraint("operation IN ('insert', 'update', 'delete')", name='operation_is_a_write'),
        Index('idx_audit_trail_record', 'table_name', 'record_id', 'changed_ts'),
        # The change feed reads in this order, after a cursor and under the watermark.
        Index('ix_audit_trail_xact_id_id', 'xact_id', 'id'),
        # Each upkeep pass's writes, and each undo's, read back by their stamp.
        Index('idx_audit_trail_job_run_id', 'job_run_id', postgresql_where=text('job_run_id IS NOT NULL')),
        # Finds the rows naming a parent, through `changes @> {"<column>": {"new": <key>}}`.
        Index(
            'idx_audit_trail_whole_rows',
            'changes',
            postgresql_using='gin',
            postgresql_ops={'changes': 'jsonb_path_ops'},
            postgresql_where=text("operation <> 'update'"),
        ),
        {'info': {RECORDED: False}},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    changed_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    table_name: Mapped[str] = mapped_column(Text, nullable=False)
    record_id: Mapped[str] = mapped_column(Text, nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    actor: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    traceparent: Mapped[str | None] = mapped_column(Text, nullable=True)
    baggage: Mapped[str | None] = mapped_column(Text, nullable=True)
    flow_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Null on each row written before the feed, so the feed never serves one.
    xact_id: Mapped[str | None] = mapped_column(Xid8(), nullable=True, server_default=func.pg_current_xact_id())
    session_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f'RecordChange({self.operation} {self.table_name}/{self.record_id} by {self.actor!r})'


def bind_actor(session: Session, actor: str) -> None:
    """Name who makes every write `session` sends from here on, including in the open transaction."""
    session.info[ACTOR] = actor
    if session.in_transaction():
        set_writer_settings(session, session.connection())


def bind_writer_stamp(session: Session, stamp: str) -> None:
    """Stamp every write `session` sends from here on with `stamp` as its `job_run_id`, including in the open transaction."""
    session.info[STAMP] = stamp
    if session.in_transaction():
        set_writer_settings(session, session.connection())


@contextmanager
def writes_stamped(session: Session, stamp: str) -> Iterator[None]:
    """Stamp only the writes flushed inside the block with `stamp`, then restore whatever stamped the session before."""
    before = session.info.get(STAMP)
    session.flush()
    bind_writer_stamp(session, stamp)
    try:
        yield
        session.flush()
    finally:
        if before is None:
            session.info.pop(STAMP, None)
        else:
            session.info[STAMP] = before
        if session.in_transaction():
            set_writer_settings(session, session.connection())


def set_writer_settings(session: Session, connection: Connection) -> None:
    """Each setting is transaction-local, so a pooled connection carries no request's writer into the next.

    The flow is resolved in the database session's first transaction and kept. A hold moves the
    agent session's span within the request, and the rows the request writes after it are still the
    work of the flow it arrived under.
    """
    bound = structlog.contextvars.get_contextvars()
    trace_context: dict[str, str] = {}
    propagate.inject(trace_context)
    flow = session.info.get(FLOW)
    settings = connection.execute(
        select(
            func.set_config('audit.actor', session.info.get(ACTOR) or '', True),
            func.set_config('audit.request_id', bound.get('request_id') or '', True),
            func.set_config('audit.job_run_id', session.info.get(STAMP) or bound.get('job_run_id') or '', True),
            func.set_config('audit.session_id', writing_session() or '', True),
            func.set_config('audit.traceparent', trace_context.get('traceparent', ''), True),
            func.set_config('audit.baggage', trace_context.get('baggage', ''), True),
            func.set_config('audit.flow_id', writers_flow() if flow is None else flow, True),
        )
    ).one()
    session.info[FLOW] = settings[-1]


def writing_session() -> str | None:
    """The agent session the request names in its baggage, or None for a person's own write."""
    session_id = baggage.get_baggage(SESSION_ID_MEMBER)
    return session_id if isinstance(session_id, str) and session_id else None


@event.listens_for(Session, 'after_begin')
def name_the_writer(session: Session, _transaction: SessionTransaction, connection: Connection) -> None:
    """Tell the audit trigger who writes in this transaction. The settings end with it."""
    set_writer_settings(session, connection)


class AuditTrailTable(Base):
    """What the trail records of one table. A table with no row is recorded whole."""

    __tablename__ = 'audit_trail_tables'
    __table_args__ = ({'info': {RECORDED: False}},)

    table_schema: Mapped[str] = mapped_column(Text, primary_key=True)
    table_name: Mapped[str] = mapped_column(Text, primary_key=True)
    is_recorded: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('true'))
    ignored_columns: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default=text("'{}'"))


def declare_audit_trail(connection: Connection) -> None:
    """Write what each model declares about the trail, then have Postgres attach or drop each trigger to match."""
    declared = [
        {
            'table_schema': table.schema or 'public',
            'table_name': table.name,
            'is_recorded': table.info.get(RECORDED, True),
            'ignored_columns': sorted(column.name for column in table.columns if not column.info.get(RECORDED, True)),
        }
        for table in Base.metadata.sorted_tables
    ]
    statement = insert(AuditTrailTable).values(declared)
    connection.execute(
        statement.on_conflict_do_update(
            index_elements=[AuditTrailTable.table_schema, AuditTrailTable.table_name],
            set_={'is_recorded': statement.excluded.is_recorded, 'ignored_columns': statement.excluded.ignored_columns},
        )
    )
    connection.execute(select(func.audit_trail_reconcile()))
