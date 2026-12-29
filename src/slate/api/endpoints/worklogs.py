"""Worklogs, each one go at one record: started, joined, linked, edited and finished here, and read.

A hold opens a worklog through the claims routes. These open one with no hold, move a session into
one, and record what one produced. A session holding the record's claim takes the claim with it.
`GET /worklogs/current` is the call a commit hook makes to stamp a commit with the worklog its
session is in.

A scoped client acts only under its own client id, and writes only to a worklog it opened.
`slate.worklogs.observe` is the one exception: it joins a session that commits nothing to any live
worklog.
"""

import datetime as dt
from typing import Annotated
from typing import Literal

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from pydantic import AwareDatetime
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.responses import Response

from slate import models
from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import refuse_acting_for_another
from slate.api.client_scopes import WORKLOGS_OBSERVE
from slate.api.exceptions import ForbiddenException
from slate.api.exceptions import Refusal
from slate.api.feed_cursor import FEED_CURSOR_ANSWERED
from slate.api.feed_cursor import FeedCursorNow
from slate.api.feed_cursor import with_feed_cursor
from slate.api.field_selection import WORKLOG
from slate.api.field_selection import Fields
from slate.api.field_selection import selects_resource_fields
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.read_declarations import Clock
from slate.api.read_declarations import versioned
from slate.api.resource_answers import Shape
from slate.api.resource_answers import serves_resource
from slate.models.worklog import with_worklog_claim
from slate.schemas.resource import WorklogResource
from slate.schemas.resource import WorklogResourceList
from slate.schemas.resource import WorklogResourceWritten
from slate.services.changed_since import CHANGED_SINCE_HEADER
from slate.services.changed_since import worklogs_changed_since
from slate.services.record_lookup import resolve_record
from slate.services.row_limit import PAGE_ROWS_MAX
from slate.services.row_limit import PageLimit
from slate.services.row_pages import PAGE_ANSWERED
from slate.services.row_pages import PageToken
from slate.services.row_pages import in_key_order
from slate.services.row_pages import merged_answers
from slate.services.row_pages import page_of
from slate.services.row_pages import with_page
from slate.services.worklog_views import WORKLOG_LOAD_OPTIONS
from slate.services.worklog_views import current_worklog
from slate.services.worklog_views import worklog_views
from slate.services.worklogs import edit
from slate.services.worklogs import finish
from slate.services.worklogs import join
from slate.services.worklogs import link
from slate.services.worklogs import move_claim_to
from slate.services.worklogs import open_worklog
from slate.services.worklogs import resolve_worklog
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects
from slate.tracing.named_work import name_agent_session
from slate.tracing.named_work import name_record
from slate.tracing.named_work import name_worklog

logger = structlog.get_logger()


router = APIRouter()

WorklogStateFilter = Literal['live', 'expired', 'ended', 'all']


def path_worklog(name: str, session: DbSession) -> models.Worklog:
    worklog = resolve_worklog(session, name)
    name_record(worklog.record_number)
    name_worklog(worklog)
    return worklog


WorklogFromPath = Annotated[models.Worklog, Depends(path_worklog)]


def written(session: Session, worklog: models.Worklog, now: dt.datetime, effects: WriteEffects) -> schemas.WorklogWritten:
    session.commit()
    session.refresh(worklog)
    return effects.answer(schemas.WorklogWritten, worklog=worklog_views(session, [worklog], now)[0])


def refuse_anothers_worklog(caller: OIDCIdentity | ScopedClient, worklog: models.Worklog) -> None:
    """A scoped client writes only to a worklog it opened, since its token names no worker to answer for another's."""
    if isinstance(caller, ScopedClient) and worklog.opened_by != caller.client_id:
        raise ForbiddenException(
            f'{Refusal.SCOPED_CLIENT_WRITES_ITS_OWN_WORKLOGS}; {worklog.name} was opened by {worklog.opened_by}', logger
        )


def refuse_joining_unless_live(worklog: models.Worklog, now: dt.datetime, effects: WriteEffects) -> None:
    """A session joins only a live worklog. One that ended, or whose claim ran out or ended, is history."""
    claim = worklog.claim
    if worklog.ended_ts is not None:
        stopped = f'Worklog {worklog.name} ended as {worklog.outcome} at {effects.moment(worklog.ended_ts)}.'
    elif claim is not None and claim.ended_ts is not None:
        stopped = f"Worklog {worklog.name}'s claim ended as {claim.ending} at {effects.moment(claim.ended_ts)}."
    elif worklog.is_expired(now) and claim is not None:
        stopped = f"Worklog {worklog.name}'s claim ran out at {effects.moment(claim.expires_ts)}."
    else:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f'{stopped} Hold #{worklog.record_number}, or start a worklog on it, to work it again.',
    )


@router.get(
    '', response_model=list[schemas.Worklog], status_code=status.HTTP_200_OK, responses=merged_answers(FEED_CURSOR_ANSWERED, PAGE_ANSWERED)
)
@serves_resource(WorklogResourceList)
@selects_resource_fields(WORKLOG)
@versioned(reads={'audit_trail', 'feed_epochs', 'span_hour_amounts'}, clocks={Clock.ENDS})
def read_many(
    cursor: FeedCursorNow,
    session: DbSession,
    request: Request,
    response: Response,
    shape: Shape,
    selection: Fields,
    record: str | None = Query(None, description='Worklogs on this record, by number'),
    agent_session: str | None = Query(None, alias='session', description='Worklogs this agent session joined'),
    state: Annotated[WorklogStateFilter, Query(description='live is under way; expired lost its claim; ended is history')] = 'live',
    changed_since: Annotated[
        AwareDatetime | None,
        Query(description='Only worklogs that read differently than they did at this instant, RFC 3339 with an offset'),
    ] = None,
    limit: PageLimit = PAGE_ROWS_MAX,
    page_token: PageToken = None,
):
    """Worklogs, the live ones and `all` latest started first, the expired and ended latest stopped first, a page at a time.

    The default reads the live ones: what is under way now. Under a limit, the expired and ended
    reads keep the worklogs that most recently ran out or ended, however long ago each started.
    `Slate-Feed-Cursor` says where the change feed stood before the read, and the resource list
    carries it as `feed_cursor` too. `X-Total-Count` counts every match, and `Link` rel="next"
    reads the next page. `changed_since` keeps the worklogs that a write changed since that instant,
    and each whose claim ran out since. The answer then carries the instant back as `Slate-Changed-Since`.
    """
    now = dt.datetime.now(dt.UTC)
    latest_first = models.Worklog.held_until(now) if state in ('expired', 'ended') else models.Worklog.started_ts
    query = with_worklog_claim(select(models.Worklog.id)).order_by(latest_first.desc(), models.Worklog.id.desc())
    if record is not None:
        number = resolve_record(session, record).number
        name_record(number)
        query = query.where(models.Worklog.record_number == number)
    if agent_session is not None:
        name_agent_session(agent_session)
        query = query.where(
            models.Worklog.id.in_(select(models.WorklogSpan.worklog_id).where(models.WorklogSpan.session_id == agent_session))
        )
    if state == 'live':
        query = query.where(models.Worklog.is_live(now))
    elif state == 'expired':
        query = query.where(models.Worklog.is_expired(now))
    elif state == 'ended':
        query = query.where(models.Worklog.is_ended)
    if changed_since is not None:
        query = query.where(models.Worklog.id.in_(worklogs_changed_since(changed_since, now)))
    ids = list(session.scalars(query).all())
    page = page_of(ids, limit, page_token)
    shown = ids[page.start : page.end]
    loaded = session.scalars(with_worklog_claim(select(models.Worklog)).options(*WORKLOG_LOAD_OPTIONS).where(models.Worklog.id.in_(shown)))
    worklogs = worklog_views(session, in_key_order(shown, loaded if shown else [], key=lambda worklog: worklog.id), now)
    answer = with_feed_cursor(shape.answer(worklogs, feed_cursor=str(cursor)), response, cursor)
    if changed_since is not None:
        # A resource answer is a response of its own, so the header goes on whichever one is sent.
        (answer if isinstance(answer, Response) else response).headers[CHANGED_SINCE_HEADER] = changed_since.isoformat()
    return with_page(answer, request, response, page)


@router.get('/current', response_model=schemas.Worklog | None, status_code=status.HTTP_200_OK)
@serves_resource(WorklogResource, nullable=True)
@selects_resource_fields(WORKLOG)
@versioned(reads={'span_hour_amounts'}, clocks={Clock.ENDS})
def read_current(session: DbSession, agent_session: Annotated[str, Query(alias='session', min_length=1)], shape: Shape, selection: Fields):
    """The live worklog the agent session is in now, or null when it is in none.

    A commit hook stamps the commit with this worklog's name. A worklog whose claim ran out or ended
    is not live, so it answers null too.
    """
    name_agent_session(agent_session)
    now = dt.datetime.now(dt.UTC)
    worklog = current_worklog(session, agent_session, now)
    if worklog is None:
        return shape.answer(None)
    name_record(worklog.record_number)
    name_worklog(worklog)
    return shape.answer(worklog_views(session, [worklog], now)[0])


@router.get('/{name}', response_model=schemas.Worklog, status_code=status.HTTP_200_OK, responses=FEED_CURSOR_ANSWERED)
@serves_resource(WorklogResource)
@selects_resource_fields(WORKLOG)
@versioned(reads={'audit_trail', 'feed_epochs', 'span_hour_amounts'}, clocks={Clock.ENDS})
def read_one(cursor: FeedCursorNow, worklog: WorklogFromPath, session: DbSession, response: Response, shape: Shape, selection: Fields):
    """One worklog by its name, `<record>.<sequence>`, with its spans, links, claim and waits.

    `Slate-Feed-Cursor` says where the change feed stood before the read, under either media type.
    """
    return with_feed_cursor(shape.answer(worklog_views(session, [worklog], dt.datetime.now(dt.UTC))[0]), response, cursor)


@router.post('', response_model=schemas.WorklogWritten, status_code=status.HTTP_201_CREATED)
@serves_resource(WorklogResourceWritten)
def start(request: schemas.WorklogStart, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape):
    """Open a worklog on a record with no hold, for discussing an idea, or for another step under a claim held.

    `session` joins it, leaving any other worklog it was in, named in `side_effects`. Where that
    session holds the record's live claim, the claim moves to it, named too. Each worklog already
    open on the record is a warning, since joining it may be what was meant.
    """
    refuse_acting_for_another(caller, request.opened_by, Refusal.SCOPED_CLIENT_WRITES_WORKLOGS_AS_ITSELF)
    record = resolve_record(session, request.record)
    name_record(record.number)
    name_agent_session(request.session)
    now = dt.datetime.now(dt.UTC)
    unended = session.scalars(
        select(models.Worklog).where(models.Worklog.record_number == record.number, models.Worklog.ended_ts.is_(None))
    ).all()
    for other in (each for each in unended if each.is_live(now)):
        effects.warn(
            WriteEffectCode.OPEN_WORKLOG,
            f'Worklog {other.name} on #{record.number} is open since {effects.moment(other.started_ts)}, opened by {other.opened_by}. '
            f'Joining it keeps one go at #{record.number} in one worklog.',
            record.number,
        )
    worklog = open_worklog(session, record.number, request.opened_by, now, step=request.step)
    name_worklog(worklog)
    if request.session is not None:
        join(session, worklog, request.session, request.host, request.directory, now, effects)
        move_claim_to(session, worklog, request.session, now, effects, opened=True)
    return shape.answer(written(session, worklog, now, effects))


@router.post('/{name}/join', response_model=schemas.WorklogWritten, status_code=status.HTTP_200_OK)
@serves_resource(WorklogResourceWritten)
def join_worklog(
    worklog: WorklogFromPath, request: schemas.WorklogJoin, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape
):
    """Put the agent session in the worklog from now, ending its span in any other, named in `side_effects`.

    A session is in one worklog at a time, so its spans never overlap. Where the session holds the
    record's live claim, the claim moves to the worklog, even when the session was in it already.
    409 when the worklog ended, or its claim ran out or ended.
    """
    if not (isinstance(caller, ScopedClient) and WORKLOGS_OBSERVE in caller.scopes):
        refuse_anothers_worklog(caller, worklog)
    name_agent_session(request.session)
    now = dt.datetime.now(dt.UTC)
    refuse_joining_unless_live(worklog, now, effects)
    join(session, worklog, request.session, request.host, request.directory, now, effects)
    move_claim_to(session, worklog, request.session, now, effects)
    return shape.answer(written(session, worklog, now, effects))


@router.post('/{name}/finish', response_model=schemas.WorklogWritten, status_code=status.HTTP_200_OK)
@serves_resource(WorklogResourceWritten)
def finish_worklog(
    worklog: WorklogFromPath, request: schemas.WorklogFinish, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape
):
    """End the worklog by hand, as `finished`, with every span still open in it.

    A claim that opened it keeps holding its record, with a warning. A worklog already ended changes
    nothing and warns. A scoped client finishes only a worklog it opened.
    """
    refuse_acting_for_another(caller, request.finished_by, Refusal.SCOPED_CLIENT_WRITES_WORKLOGS_AS_ITSELF)
    refuse_anothers_worklog(caller, worklog)
    now = dt.datetime.now(dt.UTC)
    finish(worklog, request.finished_by, now, effects)
    return shape.answer(written(session, worklog, now, effects))


@router.post('/{name}/links', response_model=schemas.WorklogWritten, status_code=status.HTTP_200_OK)
@serves_resource(WorklogResourceWritten)
def link_to_worklog(
    worklog: WorklogFromPath, request: schemas.WorklogLinkAdd, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape
):
    """Record a commit, pull request or landing the worklog produced. slate stores the ref as given and never follows it.

    A ref the worklog already links changes nothing and warns. A worklog that ended still takes a
    link, since a pull request lands after the claim that made it is done. A commit with a repo
    grows the footprint of the worklog's issue: its repo joins by the commit's sha, or its `paths`
    join that member's. A scoped client links only a worklog it opened.
    """
    refuse_acting_for_another(caller, request.linked_by, Refusal.SCOPED_CLIENT_WRITES_WORKLOGS_AS_ITSELF)
    refuse_anothers_worklog(caller, worklog)
    now = dt.datetime.now(dt.UTC)
    link(session, worklog, request, now, effects)
    return shape.answer(written(session, worklog, now, effects))


@router.patch('/{name}', response_model=schemas.WorklogWritten, status_code=status.HTTP_200_OK)
@serves_resource(WorklogResourceWritten)
def update(
    worklog: WorklogFromPath, request: schemas.WorklogUpdate, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape
):
    """Set the step of its record's life the worklog performed. `step: null` clears it."""
    refuse_anothers_worklog(caller, worklog)
    edit(worklog, request, effects)
    return shape.answer(written(session, worklog, dt.datetime.now(dt.UTC), effects))
