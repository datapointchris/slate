"""Where the change feed stood when a read answered, so a follower starts from the state the read printed.

A read of `slate/records` or `slate/worklogs`, or of one resource in either, answers the cursor in
the `Slate-Feed-Cursor` header under every media type. A resource list also carries it as
`feed_cursor` beside `items`, so a printed list holds its own cursor. A record keeps its
resource's shape, so it carries the cursor only in the header.

`FeedCursorNow` reads the cursor before the handler's own reads, and before any path dependency
that loads the record, as long as the handler names it first. So every write the answer misses
sorts after the cursor, and a follower reading the feed from it misses none. `docs/change-feed.md`
says why the order holds.
"""

from typing import Annotated
from typing import Any

from fastapi import Depends
from starlette.responses import Response

from slate.api.callers import DbSession
from slate.services.change_feed import Cursor
from slate.services.change_feed import feed_position

FEED_CURSOR_HEADER = 'Slate-Feed-Cursor'


def feed_cursor_answered(description: str) -> dict[int | str, dict[str, Any]]:
    """The header as a route serving it declares it under its 200, for the OpenAPI document."""
    return {200: {'headers': {FEED_CURSOR_HEADER: {'description': description, 'schema': {'type': 'string'}}}}}


# Each read of a followable collection or resource declares it so.
FEED_CURSOR_ANSWERED = feed_cursor_answered('Where the change feed stood before this read, which `GET /changes` takes as `after`')


def feed_cursor_now(session: DbSession) -> Cursor:
    return feed_position(session)


FeedCursorNow = Annotated[Cursor, Depends(feed_cursor_now)]


def with_feed_cursor[T](answer: T, response: Response, cursor: Cursor) -> T:
    """`answer` carrying `cursor` in its header, whether the handler answers a model or a response of its own."""
    target = answer if isinstance(answer, Response) else response
    target.headers[FEED_CURSOR_HEADER] = str(cursor)
    return answer
