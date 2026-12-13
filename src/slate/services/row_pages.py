"""One page of a growing list: its rows, how many match, and the token for the next. `docs/records.md` gives the contract."""

import base64
import binascii
import hashlib
from collections.abc import Callable
from collections.abc import Hashable
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status

from slate import schemas

PAGE_TOKEN = 'page_token'
TOTAL_COUNT_HEADER = 'X-Total-Count'
LINK_HEADER = 'Link'
PAGE_MOVED = 'page_moved'

PageToken = Annotated[
    str | None,
    Query(alias=PAGE_TOKEN, description='The `page_token` in the last answer\'s `Link` rel="next". Omit for the first page.'),
]

PAGE_ANSWERED: dict[int | str, dict[str, Any]] = {
    status.HTTP_200_OK: {
        'headers': {
            TOTAL_COUNT_HEADER: {'description': 'How many rows match across every page', 'schema': {'type': 'integer'}},
            LINK_HEADER: {'description': 'The next page as `<url>; rel="next"`, sent only while rows remain', 'schema': {'type': 'string'}},
        }
    },
    status.HTTP_410_GONE: {'model': schemas.PageMoved, 'description': 'The rows before the page moved since its token was read'},
}


def merged_answers(*answers: dict[int | str, dict[str, Any]]) -> dict[int | str, dict[str, Any]]:
    """Several declared answers as one, joining the headers that two declare under one status."""
    merged: dict[int | str, dict[str, Any]] = {}
    for answer in answers:
        for code, declared in answer.items():
            into = merged.setdefault(code, {})
            headers = {**into.get('headers', {}), **declared.get('headers', {})}
            into.update(declared)
            if headers:
                into['headers'] = headers
    return merged


@dataclass(frozen=True)
class Page:
    """The keys `start` to `end` of `total`, and the token of the page after it, None on the last."""

    start: int
    end: int
    total: int
    next_token: str | None


def page_of(keys: Sequence[Hashable], limit: int | None, token: str | None) -> Page:
    """The page of `keys` that `token` starts, at most `limit` long, or 410 `page_moved` where the keys before it changed."""
    start, before = read_token(token)
    if start and (start > len(keys) or digest(keys[:start]) != before):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={
                'message': 'the rows before this page moved since its token was read; read the list again from its first page',
                'code': PAGE_MOVED,
            },
        )
    end = len(keys) if limit is None else min(len(keys), start + limit)
    more = end < len(keys) and limit != 0
    return Page(start, end, len(keys), token_of(end, digest(keys[:end])) if more else None)


def with_page[T](answer: T, request: Request, response: Response, page: Page) -> T:
    """`answer` carrying the page's total and its next page's link, whether the handler answers a model or a response of its own."""
    target = answer if isinstance(answer, Response) else response
    target.headers[TOTAL_COUNT_HEADER] = str(page.total)
    if page.next_token is not None:
        query = [(key, value) for key, value in request.query_params.multi_items() if key != PAGE_TOKEN]
        target.headers[LINK_HEADER] = f'<{request.url.path}?{urlencode([*query, (PAGE_TOKEN, page.next_token)])}>; rel="next"'
    return answer


def in_key_order[Row](keys: Iterable[Hashable], rows: Iterable[Row], key: Callable[[Row], Hashable]) -> list[Row]:
    """`rows` in the order of `keys`, leaving out a key no row answers, such as one deleted since the keys were read."""
    by_key = {key(row): row for row in rows}
    return [by_key[k] for k in keys if k in by_key]


def digest(keys: Sequence[Hashable]) -> str:
    return hashlib.sha256('\x1f'.join(map(str, keys)).encode()).hexdigest()[:16]


def token_of(start: int, before: str) -> str:
    return base64.urlsafe_b64encode(f'{start}.{before}'.encode()).decode().rstrip('=')


def read_token(token: str | None) -> tuple[int, str]:
    if token is None:
        return 0, ''
    try:
        start, before = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)).decode().split('.')
        if int(start) < 0:
            raise ValueError(start)
        return int(start), before
    except (binascii.Error, UnicodeDecodeError, ValueError) as unread:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f'page_token {token!r} is no token this API wrote'
        ) from unread
