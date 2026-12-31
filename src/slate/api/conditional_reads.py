"""A GET answers 304 Not Modified where nothing its route declares has moved since the tag the caller sends back.

This is RFC 9110's conditional request. Each 200 on a tagged route carries a weak `ETag`:

    W/"<prefix>.<watermark>.<rows>"          a route the trail mark versions
    W/"<prefix>.<watermark>.<rows>.<spend>"  a route that reads spend as well

The prefix hashes the release and the process's start, the database and its server's start, the path, the sorted query,
`Accept`, `Slate-Follow-Redirects`, the fields selected, the caller's scopes, and a reading of each
clock the route declares. The marks follow: the watermark, the trail rows that `mark_trail`
counts, and on a spend route the rows that `mark_table` counts for `agent_sessions`. A request
whose `If-None-Match` names a tag with the current prefix, whose marks show nothing committed
since, answers 304 with no body and composes nothing.

The version reads first, in a REPEATABLE READ transaction that ends before the request waits on
anything. The answer then reads in one snapshot of its own, at the tag's version or after it. So a
write landing between them costs the next read a whole answer, never a stale 304. A version that
fails to read answers 200 untagged, and so does a transaction that has written.

A miss takes the answer that `answer_memo` holds at the same version, or boards the composition
at it. The leader composes. `ConditionalReadAnswers` tags its 200, holds its bytes, and hands them
to each reader aboard. `docs/conditional-reads.md` says what each route declares and why.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.metadata
import json
import re
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

import structlog
from fastapi import Request
from fastapi.routing import APIRoute
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp
from starlette.types import Message
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from slate import models
from slate.api.answer_memo import ANSWER_MEMO
from slate.api.answer_memo import Composition
from slate.api.answer_memo import HeldAnswer
from slate.api.callers import FOLLOW_REDIRECTS_HEADER
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.connection_admission import place_given_up
from slate.api.feed_cursor import FEED_CURSOR_HEADER
from slate.api.field_selection import Selection
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.read_declarations import WHOLE_ANSWER
from slate.api.read_declarations import Clock
from slate.api.read_declarations import ReadDeclaration
from slate.api.read_declarations import declaration_of
from slate.api.read_declarations import version_inputs
from slate.api.request_zone import CALENDAR_FALLBACK_ZONE
from slate.api.resource_answers import SELECTION_STATE
from slate.services import trail_marks
from slate.services.change_feed import feed_position
from slate.services.record_scores import HELD_FOR
from slate.services.trail_marks import TrailMark

logger = structlog.get_logger()

RELEASE = importlib.metadata.version('slate')
# A restart may change a setting that an answer reads, such as a check's due days, with the release unchanged.
PROCESS_STARTED = time.time_ns()

# The table whose own trail rows a route reading spend counts, since spend writes sit beside them.
SPEND_MARKED = 'agent_sessions'

# How far behind the current watermark a tag may lie and still be checked, in transaction ids.
# Production ran 174,627 in the 24 hours to 2026-12-28 19:32 EST and 1,109,225 in the week to then,
# read from the change feed's cursors. So a tag about a day old is still checked, and one older
# answers a plain 200, which bounds the rows a check scans.
MOST_TRANSACTIONS_BEHIND = 200_000

# How many tags an `If-None-Match` names that are read, so a long header costs a bounded check.
MOST_TAGS_READ = 4

# A held answer revalidates on every read, and no shared cache stores it.
CACHE_CONTROL = 'private, no-cache'

TAG_SHAPE = re.compile(r'(?:W/)?"(?P<prefix>[0-9a-f]{32})\.(?P<watermark>\d{1,20})\.(?P<rows>\d{1,20})(?:\.(?P<spend>\d{1,20}))?"')

# The keys of `request.state` that the dependency sets, and the middleware and the request log read.
READ_TAG_STATE = 'read_tag'
COMPOSITION_STATE = 'read_composition'
READ_ANSWER_STATE = 'read_answer'


class ReadAnswer(StrEnum):
    """How a GET on a tagged route was answered, as its `request_completed` line names it."""

    NOT_MODIFIED = 'not_modified'
    HELD = 'held'
    BOARDED = 'boarded'
    COMPOSED = 'composed'
    UNTAGGED = 'untagged'


# The headers of a 200 that belong to its one request or its transport, which no held answer carries.
HEADERS_NOT_HELD = frozenset({'content-length', 'content-type', 'etag', 'cache-control', 'date', 'server', 'x-request-id'})


@dataclass(frozen=True)
class ReadTag:
    """A read's version: its prefix, the watermark, the trail rows counted, and the spend rows where the route reads spend.

    `database` is the server identity the marks were read on, which the prefix already holds.
    """

    prefix: str
    watermark: int
    rows: int
    spend_rows: int | None = None
    database: str = ''

    def __str__(self) -> str:
        spend = '' if self.spend_rows is None else f'.{self.spend_rows}'
        return f'W/"{self.prefix}.{self.watermark}.{self.rows}{spend}"'

    def marks(self, database: str) -> tuple[TrailMark, ...]:
        trail = TrailMark(database, self.watermark, self.rows)
        if self.spend_rows is None:
            return (trail,)
        return trail, TrailMark(database, self.watermark, self.spend_rows, SPEND_MARKED)


def parse_tags(header: str | None) -> list[ReadTag]:
    """Each tag of this shape that `If-None-Match` names, up to `MOST_TAGS_READ`. A tag that does not parse matches nothing."""
    tags = []
    for part in (header or '').split(',')[:MOST_TAGS_READ]:
        if (match := TAG_SHAPE.fullmatch(part.strip())) is None:
            continue
        spend = match['spend']
        tags.append(ReadTag(match['prefix'], int(match['watermark']), int(match['rows']), None if spend is None else int(spend)))
    return tags


def caller_scopes(caller: OIDCIdentity | ScopedClient) -> list[str]:
    """What the caller may reach: a person reaches every route, and a scoped client its scopes."""
    return sorted(caller.scopes) if isinstance(caller, ScopedClient) else ['person']


def clock_readings(session: Session, clocks: frozenset[Clock], zone: str, now: dt.datetime) -> dict[str, Any]:
    """A reading of each clock the route declares, as of `now`.

    The day is the calendar day in the request's zone. The hold window is the score's: one
    `HELD_FOR` epoch. The end is the earliest expiry of an unended claim still ahead, the next
    moment that a claim, and the worklog under it, stops holding with no write.
    """
    readings: dict[str, Any] = {}
    if Clock.DAY in clocks:
        readings['day'] = now.astimezone(ZoneInfo(zone)).date().isoformat()
    if Clock.HELD_FOR in clocks:
        readings['held_for'] = int(now.timestamp() // HELD_FOR.total_seconds())
    if Clock.ENDS in clocks:
        next_end = session.scalar(
            select(func.min(models.Claim.expires_ts)).where(models.Claim.ended_ts.is_(None), models.Claim.expires_ts > now)
        )
        readings['ends'] = None if next_end is None else next_end.isoformat()
    return readings


def request_prefix(request: Request, caller: OIDCIdentity | ScopedClient, database: str, clocks: dict[str, Any], selection: str) -> str:
    named = {
        'release': RELEASE,
        'process_started': PROCESS_STARTED,
        'database': database,
        'path': request.url.path,
        'query': sorted(request.query_params.multi_items()),
        'accept': request.headers.get('accept', ''),
        'follows_redirects': request.headers.get(FOLLOW_REDIRECTS_HEADER, '').lower() == 'true',
        'fields': selection,
        'scopes': caller_scopes(caller),
        'clocks': clocks,
    }
    return hashlib.sha256(json.dumps(named, sort_keys=True).encode()).hexdigest()[:32]


def current_tag(
    session: Session,
    request: Request,
    declared: ReadDeclaration,
    caller: OIDCIdentity | ScopedClient,
    now: dt.datetime,
    selection: Selection | None = None,
) -> ReadTag | None:
    """The request's version now, or None where it answers untagged, for a zone that does not exist.

    A selection narrows the clocks and marks to those its fields depend on.
    """
    inputs = version_inputs(declared) if selection is None else version_inputs(declared, selection.needs)
    try:
        clocks = clock_readings(session, inputs.clocks, request.query_params.get('timezone') or CALENDAR_FALLBACK_ZONE, now)
    except ZoneInfoNotFoundError, ValueError:
        return None
    trail = trail_marks.mark_trail(session)
    spend = trail_marks.mark_table(session, SPEND_MARKED) if inputs.spend else None
    prefix = request_prefix(request, caller, trail.database, clocks, WHOLE_ANSWER if selection is None else selection.canonical)
    return ReadTag(prefix, trail.watermark, trail.rows, None if spend is None else spend.rows, trail.database)


def nothing_committed_since(session: Session, marks: tuple[TrailMark, ...], current: ReadTag) -> bool:
    """Whether every mark still holds: none lies ahead of the current watermark or too far behind it, and none has moved."""
    for mark in marks:
        if mark.watermark > current.watermark or current.watermark - mark.watermark > MOST_TRANSACTIONS_BEHIND:
            return False
    return all(trail_marks.committed_since(session, mark) is False for mark in marks)


def tag_still_holds(session: Session, if_none_match: str | None, current: ReadTag) -> bool:
    """Whether a tag the caller sends names the current prefix, and nothing it declares has committed since."""
    for theirs in parse_tags(if_none_match):
        if theirs.prefix != current.prefix or (theirs.spend_rows is None) != (current.spend_rows is None):
            continue
        if nothing_committed_since(session, theirs.marks(current.database), current):
            return True
    return False


def answers_feed_cursor(request: Request) -> bool:
    """Whether the route's 200 declares `Slate-Feed-Cursor`, which moves with every trail row and so is read again for each answer."""
    route = request.scope.get('route')
    if not isinstance(route, APIRoute):
        return False
    return FEED_CURSOR_HEADER in route.responses.get(200, {}).get('headers', {})


def answered_headers(session: Session, request: Request, current: ReadTag, held: HeldAnswer | None) -> dict[str, str]:
    """The headers an answer composed at `current`'s version carries beside its body, with the tag and the feed cursor as of now.

    Each name is lowercase, as a held answer keeps it, so a header read again replaces its held value.
    """
    headers = {name.lower(): value for name, value in held.headers} if held is not None else {}
    headers['etag'] = str(current)
    headers['cache-control'] = CACHE_CONTROL
    if answers_feed_cursor(request):
        headers[FEED_CURSOR_HEADER.lower()] = str(feed_position(session))
    return headers


class AnsweredWithoutComposing(Exception):
    """Raised by `answer_unchanged_reads` with the answer it sends in the handler's place: a 304, or a held answer."""

    def __init__(self, response: Response) -> None:
        super().__init__(response.status_code)
        self.response = response


async def answer_without_composing(_request: Request, exc: Exception) -> Response:
    if not isinstance(exc, AnsweredWithoutComposing):
        raise exc
    return exc.response


def unchanged_answer(session: Session, request: Request, current: ReadTag) -> Response | None:
    """The 304, where a tag the caller sends still holds, else the answer the memo holds at this version, else None."""
    held = ANSWER_MEMO.answer_at(current.prefix)
    if held is not None and (held.marks != current.marks(current.database) and not nothing_committed_since(session, held.marks, current)):
        held = None
    if tag_still_holds(session, request.headers.get('if-none-match'), current):
        return Response(status_code=304, headers=answered_headers(session, request, current, held))
    if held is not None and held.body is not None:
        return held_answer_response(session, request, current, held)
    return None


def held_answer_response(session: Session, request: Request, current: ReadTag, held: HeldAnswer) -> Response:
    """The held 200, its tag and feed cursor read for this request."""
    return Response(held.body, media_type=held.media_type, headers=answered_headers(session, request, current, held))


def read_the_version(
    session: Session, request: Request, declared: ReadDeclaration, caller: OIDCIdentity | ScopedClient
) -> tuple[ReadTag | None, Response | None]:
    """The current tag and the answer that needs no composition, or None for both where the version fails to read.

    It ends the transaction it read in, so the request holds no pooled connection while it waits
    for the handler's thread or for a composition. The handler then reads in a transaction of its
    own, whose snapshot holds every commit this one saw. So the answer sits at the tag's version or
    after it. A commit between the two only sends a later reader a 200 it did not need, never a
    stale 304. A transaction that has written is left open, and its request answers untagged.
    """
    try:
        if trail_marks.has_written(session):
            return None, None
        current = current_tag(session, request, declared, caller, dt.datetime.now(dt.UTC), getattr(request.state, SELECTION_STATE, None))
        answered = None if current is None else unchanged_answer(session, request, current)
    except SQLAlchemyError as error:
        logger.warning('read_version_failed', path=request.url.path, error=str(error))
        session.rollback()
        return None, None
    session.rollback()
    return current, answered


def boarded_answer(session: Session, request: Request, current: ReadTag, held: HeldAnswer) -> Response:
    """The held 200 a reader aboard takes, after which it ends the transaction its feed cursor read in."""
    answer = held_answer_response(session, request, current, held)
    session.rollback()
    return answer


async def answer_unchanged_reads(request: Request, session: DbSession, caller: CurrentCaller) -> None:
    """Answer a tagged GET without composing where its version allows: 304 where the caller's tag holds, else a held answer.

    Otherwise the request boards the composition at its version. Its leader goes on to the
    handler, and every other reader aboard takes the leader's answer, or composes its own where
    the memo held none.
    """
    declared = declaration_of(request)
    if declared is None or not declared.tagged:
        return
    current, answered = await run_in_threadpool(read_the_version, session, request, declared, caller)
    if current is None:
        request.state.read_answer = ReadAnswer.UNTAGGED
        return
    request.state.read_tag = current
    if answered is not None:
        request.state.read_answer = ReadAnswer.NOT_MODIFIED if answered.status_code == 304 else ReadAnswer.HELD
        raise AnsweredWithoutComposing(answered)
    marks = current.marks(current.database)
    composition, leads = ANSWER_MEMO.board(current.prefix, marks)
    if not leads:
        async with place_given_up(request):
            held = await composition.wait()
        if held is not None:
            request.state.read_answer = ReadAnswer.BOARDED
            raise AnsweredWithoutComposing(await run_in_threadpool(boarded_answer, session, request, current, held))
    request.state.read_answer = ReadAnswer.COMPOSED
    if leads:
        request.state.read_composition = composition


class ConditionalReadAnswers:
    """Tags each 200 that a tagged route composes, and holds the leader's answer for the memo and every reader aboard."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or scope['method'] != 'GET':
            await self.app(scope, receive, send)
            return
        state = scope.setdefault('state', {})
        sent = SentAnswer()

        async def tagging(message: Message) -> None:
            tag = state.get(READ_TAG_STATE)
            if message['type'] == 'http.response.start' and tag is not None and message['status'] == 200:
                headers = MutableHeaders(scope=message)
                headers['ETag'] = str(tag)
                headers['Cache-Control'] = CACHE_CONTROL
                if isinstance(composition := state.get(COMPOSITION_STATE), Composition):
                    sent.start(headers, composition)
            elif message['type'] == 'http.response.body':
                sent.add(message.get('body', b''), message.get('more_body', False))
            await send(message)

        try:
            await self.app(scope, receive, tagging)
        finally:
            composition = state.get(COMPOSITION_STATE)
            tag = state.get(READ_TAG_STATE)
            if isinstance(composition, Composition) and isinstance(tag, ReadTag):
                marks = tag.marks(tag.database)
                ANSWER_MEMO.end(tag.prefix, marks, composition, sent.held(marks))


class SentAnswer:
    """The 200 a leader sent, kept while it fits the memo's admission or readers wait aboard for it, else only its headers.

    Once the body passes the admission with no reader aboard, the chunks kept so far are dropped and
    later ones are not kept, so a slow client never pins a large streamed body.
    """

    def __init__(self) -> None:
        self.headers: MutableHeaders | None = None
        self.composition: Composition | None = None
        self.chunks: list[bytes] | None = None
        self.size = 0
        self.dropped = False
        self.whole = False

    def start(self, headers: MutableHeaders, composition: Composition) -> None:
        self.headers = headers
        self.composition = composition
        self.chunks = []

    def add(self, chunk: bytes, more: bool) -> None:
        if self.chunks is None or self.composition is None:
            return
        if not self.dropped:
            self.chunks.append(chunk)
            self.size += len(chunk)
            if self.size > ANSWER_MEMO.admits_up_to and not self.composition.has_readers_aboard():
                self.dropped = True
                self.chunks.clear()
        self.whole = not more

    def held(self, marks: tuple[TrailMark, ...]) -> HeldAnswer | None:
        if self.headers is None or self.chunks is None or not self.whole:
            return None
        beside = tuple((name, value) for name, value in self.headers.items() if name.lower() not in HEADERS_NOT_HELD)
        body = None if self.dropped else b''.join(self.chunks)
        return HeldAnswer(marks, self.headers.get('content-type'), beside, body)
