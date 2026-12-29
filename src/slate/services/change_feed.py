"""The audit trail served after a cursor in commit order, which `GET /changes` and every upkeep pass read.

Each trail row's `id` is drawn at insert, and the row becomes visible when its transaction commits.
So a cursor on `id` skips a row whose transaction commits late. The feed orders by the pair
`(xact_id, id)` instead, and serves only rows whose transaction is below
`pg_snapshot_xmin(pg_current_snapshot())`, the oldest one still running. A row below that has
committed or rolled back, and no later commit can sort before it. `docs/change-feed.md` says why,
and what the watermark costs.

A cursor is `<epoch>.<xact_id>.<id>`, opaque to a reader. An epoch is a stretch of the trail whose
transaction ids come from one server. A trail whose highest `xact_id` is ahead of the server was
restored from a dump, so each read checks for that with `pg_snapshot_xmax`, which assigns no
transaction id, and opens a new epoch where it finds one. A cursor from an older epoch then answers
410 `feed_restored`.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterator
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import structlog
from fastapi import HTTPException
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import Engine
from sqlalchemy import Select
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from slate import models
from slate.models.record_change import Xid8

logger = structlog.get_logger()

Change = models.RecordChange

# The error a cursor from before a restore answers, beside its 410.
FEED_RESTORED = 'feed_restored'
CURSOR_SHAPE = re.compile(r'(\d+)\.(\d+)\.(\d+)')
# Taken while opening an epoch, so two readers finding one restore open one epoch.
EPOCH_LOCK = 'slate.feed_epochs'


@dataclass(frozen=True, order=True)
class Cursor:
    """A place in the feed: the epoch, and the last row read in it as its transaction id and row id."""

    epoch: int
    xact: int
    row: int

    def __str__(self) -> str:
        return f'{self.epoch}.{self.xact}.{self.row}'

    @classmethod
    def parse(cls, text: str) -> Cursor:
        if (match := CURSOR_SHAPE.fullmatch(text)) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f'{text!r} is not a feed cursor; pass back the `next` a read of /changes answered',
            )
        return cls(*(int(part) for part in match.groups()))


def as_xid8(xact: int) -> ColumnElement:
    return cast(literal(str(xact)), Xid8())


def watermark() -> ColumnElement:
    """The oldest transaction still running anywhere on the server. Every row below it has ended."""
    return func.pg_snapshot_xmin(func.pg_current_snapshot())


def server_next_xact() -> ColumnElement:
    """The server's next transaction id, not yet handed out. A trail row at or above it came from another server."""
    return func.pg_snapshot_xmax(func.pg_current_snapshot())


def newest_epoch(session: Session) -> models.FeedEpoch:
    return session.scalars(select(models.FeedEpoch).order_by(models.FeedEpoch.id.desc()).limit(1)).one()


def current_epoch(session: Session) -> models.FeedEpoch:
    """The trail's current epoch, after opening a new one where the trail is ahead of its server."""
    epoch = newest_epoch(session)
    if not trail_is_ahead(session, epoch):
        return epoch
    with epoch_opener(session) as opener:
        opener.execute(select(func.pg_advisory_xact_lock(func.hashtext(EPOCH_LOCK))))
        epoch = newest_epoch(opener)
        if not trail_is_ahead(opener, epoch):
            return epoch
        ahead = Change.xact_id >= server_next_xact()
        newest_ahead = opener.scalar(select(func.max(Change.id)).where(Change.id > epoch.after_row_id, ahead))
        restored = models.FeedEpoch(after_row_id=newest_ahead, reason='restore')
        opener.add(restored)
        opener.commit()
    logger.warning('feed_epoch_opened', epoch=restored.id, after_row_id=restored.after_row_id, previous_epoch=epoch.id)
    return restored


@contextmanager
def epoch_opener(session: Session) -> Iterator[Session]:
    """A READ COMMITTED session of its own, so its read under the epoch lock sees the epoch the lock's last holder committed.

    The reader's own transaction may read at REPEATABLE READ, whose snapshot predates the lock. A
    session bound to a connection already open, as a test's shared transaction is, opens the epoch
    itself.
    """
    bind = session.get_bind()
    if not isinstance(bind, Engine):
        yield session
        return
    with Session(bind.execution_options(isolation_level='READ COMMITTED'), autoflush=False, expire_on_commit=False) as opener:
        yield opener


def trail_is_ahead(session: Session, epoch: models.FeedEpoch) -> bool:
    """Whether a row of the epoch came from another server.

    The reader's own transaction is still running, so its id can sit at the snapshot's `xmax`, and
    the rows it wrote are left out: a read after a write in one transaction is no restore.
    """
    own = func.pg_current_xact_id_if_assigned()
    ahead = select(Change.id).where(
        Change.id > epoch.after_row_id, Change.xact_id >= server_next_xact(), Change.xact_id.is_distinct_from(own)
    )
    return session.scalar(ahead.limit(1)) is not None


def epoch_start(epoch: models.FeedEpoch) -> Cursor:
    return Cursor(epoch.id, 0, epoch.after_row_id)


def in_epoch(epoch: models.FeedEpoch) -> ColumnElement[bool]:
    return (Change.id > epoch.after_row_id) & Change.xact_id.is_not(None)


def after(cursor: Cursor) -> ColumnElement[bool]:
    return tuple_(Change.xact_id, Change.id) > tuple_(as_xid8(cursor.xact), literal(cursor.row))


def up_to(cursor: Cursor) -> ColumnElement[bool]:
    return tuple_(Change.xact_id, Change.id) <= tuple_(as_xid8(cursor.xact), literal(cursor.row))


def visible_rows(epoch: models.FeedEpoch, start: Cursor) -> Select[models.RecordChange]:
    """Every row of `epoch` after `start` below the watermark, in commit order."""
    return select(Change).where(in_epoch(epoch), after(start), Change.xact_id < watermark()).order_by(Change.xact_id, Change.id)


def cursor_of(epoch: models.FeedEpoch, row: models.RecordChange) -> Cursor:
    return Cursor(epoch.id, int(row.xact_id or 0), row.id)


def checked_cursor(session: Session, epoch: models.FeedEpoch, cursor: Cursor) -> Cursor:
    """`cursor` where it is from `epoch`, else 410 `feed_restored`."""
    if cursor.epoch != epoch.id:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={
                'message': f'the trail was restored since cursor {cursor} was read; read again from the start of epoch {epoch.id}',
                'code': FEED_RESTORED,
                'epoch': epoch.id,
                'start': str(epoch_start(epoch)),
            },
        )
    return cursor


@dataclass(frozen=True)
class FeedPage:
    """`rows` after the cursor read, `next` the cursor after the last of them, and `more` whether another waits."""

    epoch: models.FeedEpoch
    rows: Sequence[models.RecordChange]
    next: Cursor
    more: bool


def read_feed(session: Session, start: Cursor | None, limit: int) -> FeedPage:
    """Up to `limit` rows after `start`, or after the epoch's start where `start` is None."""
    epoch = current_epoch(session)
    cursor = epoch_start(epoch) if start is None else checked_cursor(session, epoch, start)
    rows = session.scalars(visible_rows(epoch, cursor).limit(limit + 1)).all()
    page = rows[:limit]
    return FeedPage(epoch=epoch, rows=page, next=cursor_of(epoch, page[-1]) if page else cursor, more=len(rows) > limit)


def feed_position(session: Session) -> Cursor:
    """Where the feed stands now: its newest row below the watermark, or the epoch's start where none is.

    A read that takes this before anything else answers a state holding every row up to the
    cursor, because each of those rows committed before the read's own statements began. So a
    follower reading the feed from it misses no write. A row that commits between this and the
    read is served after the cursor too, and the follower reads it as a change it already holds.
    """
    epoch = current_epoch(session)
    newest = select(Change.xact_id, Change.id).where(in_epoch(epoch), Change.xact_id < watermark())
    row = session.execute(newest.order_by(Change.xact_id.desc(), Change.id.desc()).limit(1)).first()
    return epoch_start(epoch) if row is None else Cursor(epoch.id, int(row.xact_id), row.id)


def watermark_age(session: Session, now: dt.datetime) -> dt.timedelta:
    """How long the oldest committed row has waited behind the watermark, or zero where none waits."""
    oldest = session.scalar(select(func.min(Change.changed_ts)).where(Change.xact_id >= watermark()))
    return dt.timedelta(0) if oldest is None else max(now - oldest, dt.timedelta(0))
