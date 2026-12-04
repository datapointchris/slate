"""Who makes each write, which the `audit_trail` trigger reads from the transaction-local `audit.*` settings.

`set_writer_settings` sets them, and `name_the_writer` calls it each time a session begins a
transaction. The API binds the caller's actor to the session where it resolves the caller: a
person's username, else their `sub`, or a service client's id. `request_id` comes from structlog's
context, where the request middleware binds it. `session_id` is the agent session the request
names in its `fleet.session.id` baggage member, so a session's write stays apart from its person's
under one login. `job_run_id` is the upkeep pass that `bind_writer_stamp` names, as `upkeep/<id>`,
or the undo of one, as `upkeep-undo/<id>`. Elsewhere it is the run a batch job binds in structlog's
context. `traceparent` and `baggage` are the span writing and its baggage, so a reader of the
change can follow it to the trace that made it. `flow_id` is the write's flow, which
`tracing/writer_flow.py` resolves once per database session, and so once per request.

This sits above the models because resolving the flow reads the worklog model, and the models
read the audit trail's declarations. `database/session.py` imports it, so the listener is
registered wherever a session is made.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import structlog
from opentelemetry import baggage
from opentelemetry import propagate
from sqlalchemy import Connection
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import SessionTransaction

from slate.tracing.writer_flow import SESSION_ID_MEMBER
from slate.tracing.writer_flow import writers_flow

ACTOR = 'record_changes_actor'
FLOW = 'record_changes_flow'
# The session key naming what stamps a write's `job_run_id`, which `bind_writer_stamp` sets.
STAMP = 'record_changes_stamp'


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
