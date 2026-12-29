"""Claims, the leases on records of any kind: held, extended, waited on, resumed, advanced, adopted and released here, and listed.

Every write answers the claim beside its side effects and warnings. A scoped client acts only
under its own client id. It releases a claim that id holds, or another holder's that waits on a window.
"""

import datetime as dt
from typing import Annotated
from typing import Literal

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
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
from slate.api.exceptions import ForbiddenException
from slate.api.exceptions import Refusal
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import selects_answer_fields
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.read_declarations import Clock
from slate.api.read_declarations import versioned
from slate.api.request_zone import RequestZone
from slate.models.claim import WINDOW_WAIT_KIND
from slate.services.changed_since import CHANGED_SINCE_HEADER
from slate.services.changed_since import claims_changed_since
from slate.services.claim_views import claims_on_records
from slate.services.claim_views import locked_unended_claim
from slate.services.claims import adopt
from slate.services.claims import advance
from slate.services.claims import extend
from slate.services.claims import hold
from slate.services.claims import hold_next
from slate.services.claims import release
from slate.services.claims import resume
from slate.services.claims import wait
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.record_lookup import resolve_record
from slate.services.row_limit import RowLimit
from slate.services.row_limit import apply_row_limit
from slate.services.work_queue import candidates_to_hold
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffects
from slate.tracing.named_work import name_agent_session
from slate.tracing.named_work import name_record
from slate.tracing.named_work import name_worklog

logger = structlog.get_logger()
router = APIRouter()

ClaimStateFilter = Literal['live', 'expired', 'ended', 'all']


def path_record(record: str, session: DbSession) -> models.Record:
    resolved = resolve_record(session, record)
    name_record(resolved.number)
    return resolved


RecordFromPath = Annotated[models.Record, Depends(path_record)]


def refuse_claiming_for_another(caller: OIDCIdentity | ScopedClient, named: str) -> None:
    refuse_acting_for_another(caller, named, Refusal.SCOPED_CLIENT_CLAIMS_AS_ITSELF)


def refuse_releasing_anothers_claim(session: Session, number: int, client_id: str, step_finished: bool) -> None:
    """Refuse a scoped client's release of another holder's claim, unless the claim waits on a window and the release is bare.

    The read locks the claim's row, as a resume does, so a resume that lands first leaves the refusal in place.
    """
    current = locked_unended_claim(session, number)
    if current is None or current.holder == client_id:
        return
    waiting = current.open_wait
    if waiting is None or waiting.kind != WINDOW_WAIT_KIND:
        raise ForbiddenException(f'{Refusal.SCOPED_CLIENT_RELEASES_ITS_OWN}; #{number} is claimed by {current.holder}', logger)
    if step_finished:
        raise ForbiddenException(f'{Refusal.SCOPED_CLIENT_RELEASES_A_WINDOW_WAIT_BARE}; #{number} is claimed by {current.holder}', logger)


def written(session: Session, claim: models.Claim | None, now: dt.datetime, effects: WriteEffects) -> schemas.ClaimWritten:
    """Commit and answer the claim, naming its record and worklog on the span, which is how `hold --next` names what it took."""
    if claim is not None:
        name_record(claim.record_number)
        if claim.worklog is not None:
            name_worklog(claim.worklog)
    session.commit()
    on_record = claims_on_records(session, [claim], now)[0] if claim is not None else None
    return effects.answer(schemas.ClaimWritten, claim=on_record)


@router.get('', response_model=list[schemas.ClaimOnRecord], status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.ClaimOnRecord))
@versioned(reads={'audit_trail'}, clocks={Clock.ENDS})
def read_many(
    session: DbSession,
    response: Response,
    selection: Fields,
    holder: str | None = Query(None, description="Claims whose holder starts with this, such as 'claude-code/'"),
    record: str | None = Query(None, description='Claims on this record, by number'),
    state: Annotated[ClaimStateFilter, Query(description='live holds its record now; expired ran out unended; ended is history')] = 'live',
    changed_since: Annotated[
        AwareDatetime | None, Query(description='Only claims that read differently than they did at this instant, RFC 3339 with an offset')
    ] = None,
    limit: RowLimit = None,
):
    """Claims, latest started first. The default reads the live ones: who holds what now.

    `changed_since` keeps the claims that a write changed since that instant, and each that ran out since.
    The answer then carries the instant back as `Slate-Changed-Since`.
    """
    now = dt.datetime.now(dt.UTC)
    query = select(models.Claim).order_by(models.Claim.started_ts.desc(), models.Claim.id.desc())
    if holder:
        query = query.where(models.Claim.holder.startswith(holder, autoescape=True))
    if record is not None:
        number = resolve_record(session, record).number
        name_record(number)
        query = query.where(models.Claim.record_number == number)
    if state == 'live':
        query = query.where(models.Claim.is_live(now))
    elif state == 'expired':
        query = query.where(models.Claim.is_expired(now))
    elif state == 'ended':
        query = query.where(models.Claim.ended_ts.is_not(None))
    if changed_since is not None:
        query = query.where(models.Claim.id.in_(claims_changed_since(changed_since, now)))
        response.headers[CHANGED_SINCE_HEADER] = changed_since.isoformat()
    return selection.answer(claims_on_records(session, list(session.scalars(apply_row_limit(query, limit)).all()), now), response)


@router.post('', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def hold_claim(request: schemas.ClaimHold, session: DbSession, zone: RequestZone, caller: CurrentCaller, effects: Effects):
    """Hold a claim on one record of any kind.

    Another holder's live claim refuses it with 409. Everything else a hold
    finds is a warning: the record closed, incoming or deferred, and each
    neighbor that is open or claimed by someone else. Holding a record already
    held by the same holder changes nothing and warns, because only an extend
    moves an expiry.
    """
    refuse_claiming_for_another(caller, request.holder)
    record = resolve_record(session, request.record)
    name_record(record.number)
    name_agent_session(request.session)
    now = calendar_now(zone)[1]
    return written(session, hold(session, record, request, now, zone, effects), now, effects)


@router.post('/next', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def hold_next_claim(request: schemas.ClaimHoldNext, session: DbSession, zone: RequestZone, caller: CurrentCaller, effects: Effects):
    """Hold the head of `GET /queue?step=build`, narrowed by the same filters.

    Two callers asking at once never hold the same issue: the one that loses
    the insert moves on to the next. It passes over the plan of an initiative
    another holder claims, as the queue does. With nothing to hold, `claim` is
    null and a warning says whether nothing was ready or whose plan it passed over.
    """
    refuse_claiming_for_another(caller, request.holder)
    name_agent_session(request.session)
    now = calendar_now(zone)[1]
    candidates = candidates_to_hold(session, measure_readiness(session, now, zone), request, request.holder, now)
    return written(session, hold_next(session, candidates.issues, candidates.passed_over, request, now, zone, effects), now, effects)


@router.post('/{record}/extend', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def extend_claim(record: RecordFromPath, request: schemas.ClaimExtend, session: DbSession, caller: CurrentCaller, effects: Effects):
    """Move the holder's claim's expiry to `minutes` from now. 409 when the holder holds no claim on the record."""
    refuse_claiming_for_another(caller, request.holder)
    now = dt.datetime.now(dt.UTC)
    return written(session, extend(session, record.number, request.holder, request.minutes, now, effects), now, effects)


@router.post('/{record}/wait', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def wait_on_claim(record: RecordFromPath, request: schemas.ClaimWaitStart, session: DbSession, caller: CurrentCaller, effects: Effects):
    """Mark the holder's claim as waiting on something, which every read of it shows until the holder resumes.

    The claim still holds its record, so nobody else can take it. A new wait ends the one before it,
    named in `side_effects`. A wait naming no `kind` stores `unstated`, and an unknown one answers 422
    naming the known ones. 409 when the holder holds no claim on the record, or it ran out.
    """
    refuse_claiming_for_another(caller, request.holder)
    now = dt.datetime.now(dt.UTC)
    return written(session, wait(session, record.number, request.holder, request.waiting_on, request.kind, now, effects), now, effects)


@router.post('/{record}/resume', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def resume_claim(record: RecordFromPath, request: schemas.ClaimResume, session: DbSession, caller: CurrentCaller, effects: Effects):
    """End the wait on the holder's claim. A claim waiting on nothing answers a warning, not an error.

    A `session` named goes back into the claim's worklog, ending its span in any other, named in `side_effects`.
    """
    refuse_claiming_for_another(caller, request.holder)
    name_agent_session(request.session)
    now = dt.datetime.now(dt.UTC)
    return written(session, resume(session, record.number, request, now, effects), now, effects)


@router.post('/{record}/advance', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def advance_claim(record: RecordFromPath, request: schemas.ClaimAdvance, session: DbSession, caller: CurrentCaller, effects: Effects):
    """Move the holder's claim to a new worklog of `step`, ending the one it is on, in one transaction.

    A later step ends that worklog `finished`, which checks its step, and an earlier one ends it
    `moved_back`, which checks nothing. The new worklog's `follows` names the one ended. The claim,
    and a `session` named, move into it, and an open wait ends. The holder's own claim that ran out
    holds again, and warns `claim_had_expired`. 409 on an idea, a closed record, a record with no
    claim of the holder's, and a worklog already at `step`, each naming the command that would
    succeed or the holder. 422 on a pursuit, which holds no work.
    """
    refuse_claiming_for_another(caller, request.holder)
    name_agent_session(request.session)
    now = dt.datetime.now(dt.UTC)
    return written(session, advance(session, record, request, now, effects), now, effects)


@router.post('/{record}/adopt', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def adopt_claim(record: RecordFromPath, request: schemas.ClaimAdopt, session: DbSession, caller: CurrentCaller, effects: Effects):
    """Take over the claim that `from_session` holds, for a session that died, at `step` or the step its worklog performs.

    In one transaction it ends that claim `adopted`, which checks nothing, and holds the record for
    `holder` with a worklog following the one ended. Without `step`, the new worklog takes the step
    of the old one where that is still open. A claim that ran out has already ended as expired at
    its expiry, and keeps that ending. 409 where the record holds no claim, another session holds it
    by then, or its worklog already ended with no `step` named. 422 on a pursuit, which holds no
    work. No scope reaches this route, so a service client is refused it: only a person decides that
    a session is dead.
    """
    name_agent_session(request.session)
    now = dt.datetime.now(dt.UTC)
    return written(session, adopt(session, record, request, now, effects), now, effects)


@router.post('/{record}/release', response_model=schemas.ClaimWritten, status_code=status.HTTP_200_OK)
def release_claim(record: RecordFromPath, request: schemas.ClaimRelease, session: DbSession, caller: CurrentCaller, effects: Effects):
    """End the record's claim as released. A record holding none answers a warning, not an error.

    A bare release hands the step back unfinished, so it checks nothing.
    `step_finished` says the holder finished the step, and ends the worklog
    `finished`, even where the claim ran out. A person may release another
    holder's claim, and the answer warns that it did. A scoped client releases
    a claim its own client id holds. It may release another holder's claim
    bare while that claim waits on a `window`, because a holder that parks a
    claim on a window hands its release to the queue.
    """
    refuse_claiming_for_another(caller, request.released_by)
    if isinstance(caller, ScopedClient):
        refuse_releasing_anothers_claim(session, record.number, caller.client_id, request.step_finished)
    now = dt.datetime.now(dt.UTC)
    released = release(session, record.number, request.released_by, request.step_finished, now, effects)
    return written(session, released, now, effects)
