"""The change feed: the audit trail after a cursor, in commit order, for any reader that keeps its place."""

from typing import Annotated

from fastapi import APIRouter
from fastapi import Query
from fastapi import status

from slate import schemas
from slate.api.callers import DbSession
from slate.services.change_feed import Cursor
from slate.services.change_feed import read_feed
from slate.services.row_limit import CappedRowLimit

router = APIRouter()

FEED_PAGE = 1000


@router.get('', response_model=schemas.ChangesRead, status_code=status.HTTP_200_OK)
def read(
    session: DbSession,
    after: Annotated[str | None, Query(description='The `next` an earlier read answered. Omitted, the read starts at the epoch.')] = None,
    limit: CappedRowLimit = FEED_PAGE,
) -> schemas.ChangesRead:
    """Each trail row after `after`, oldest commit first, up to `limit`.

    A row is served once every transaction older than its own has ended, so a write that commits
    late is still served after a cursor past a later row. Rows written before the feed existed are
    never served. A cursor read before the trail was restored from a dump answers 410 with
    `code: feed_restored`, the new `epoch` and its `start`, which a reader reads from again.
    """
    page = read_feed(session, None if after is None else Cursor.parse(after), limit)
    return schemas.ChangesRead(
        changes=[schemas.RecordChange.model_validate(row) for row in page.rows],
        next=str(page.next),
        more=page.more,
        epoch=page.epoch.id,
    )
