"""Any record by its number, whatever kind holds it, what an issue or an initiative waits on, and its checks.

Every open record's placed score by day reads here too, because it spans every kind.
"""

import datetime as dt
from typing import Annotated
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.responses import Response

from slate import models
from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.feed_cursor import FEED_CURSOR_ANSWERED
from slate.api.feed_cursor import FeedCursorNow
from slate.api.feed_cursor import with_feed_cursor
from slate.api.field_selection import RECORD_KINDS
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import selects_answer_fields
from slate.api.field_selection import selects_resource_fields
from slate.api.read_declarations import SELDOM_UNCHANGED
from slate.api.read_declarations import Clock
from slate.api.read_declarations import answers_untagged
from slate.api.read_declarations import versioned
from slate.api.request_tracer import RequestTracer
from slate.api.request_zone import RequestZone
from slate.api.resource_answers import ChangesQuery
from slate.api.resource_answers import Shape
from slate.api.resource_answers import serves_resource
from slate.api.time_window import TimeWindowQuery
from slate.models.record import Kind
from slate.schemas.record_read import IdeaRecord
from slate.schemas.record_read import InitiativeRecord
from slate.schemas.record_read import IssueRecord
from slate.schemas.record_read import PursuitRecord
from slate.schemas.record_read import RecordBatch
from slate.schemas.record_read import RecordRead
from slate.schemas.resource import RecordResource
from slate.schemas.resource import RecordResourceBatch
from slate.schemas.resource import RecordResourceList
from slate.schemas.resource import RecordResourceWritten
from slate.services.batch_derivations import BatchDerivations
from slate.services.estimates import record_estimates
from slate.services.idea_views import idea_detail
from slate.services.idea_views import idea_view
from slate.services.initiative_views import counted
from slate.services.initiative_views import initiative_detail
from slate.services.issue_views import calendar_now
from slate.services.issue_views import fresh_issue_detail
from slate.services.issue_views import issue_detail
from slate.services.placed_score_days import placed_score_days
from slate.services.pursuits import pursuit_detail
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.record_batches import MOST_NUMBERS
from slate.services.record_batches import compose_batch
from slate.services.record_benefits import judge
from slate.services.record_changes import record_changes
from slate.services.record_checks import add_check
from slate.services.record_checks import check_request_of
from slate.services.record_checks import checks_of
from slate.services.record_checks import request_check
from slate.services.record_checks import resolve_checked_record
from slate.services.record_checks import withdraw_check_request
from slate.services.record_dependencies import add_initiative_wait
from slate.services.record_dependencies import add_issue_dependency
from slate.services.record_dependencies import remove_initiative_wait
from slate.services.record_dependencies import remove_issue_dependency
from slate.services.record_lists import listed_records
from slate.services.record_lookup import number_asked
from slate.services.record_lookup import resolve_issue_or_initiative
from slate.services.record_lookup import resolve_record
from slate.services.record_scores import Scores
from slate.services.record_scores import score_all
from slate.services.record_scores import score_view
from slate.services.resources import kind_row
from slate.services.resources import listed_record_resources
from slate.services.resources import record_resource
from slate.services.row_limit import RowLimit
from slate.services.weights import weights_in_force
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffects
from slate.tracing.named_work import name_record

router = APIRouter()


@router.get('', response_model=list[schemas.RecordListed], status_code=status.HTTP_200_OK, responses=FEED_CURSOR_ANSWERED)
@serves_resource(RecordResourceList)
@selects_resource_fields(*RECORD_KINDS, always=EVERY_DERIVATION)
@versioned(reads={'audit_trail', 'feed_epochs', 'record_estimates', 'record_estimate_kinds'}, clocks={Clock.DAY, Clock.ENDS})
def read_many(
    cursor: FeedCursorNow,
    session: DbSession,
    response: Response,
    zone: RequestZone,
    shape: Shape,
    selection: Fields,
    search: Annotated[
        str | None,
        Query(
            description='Words that must each appear in the searched text, in any order, and double-quoted phrases that must each '
            "appear as one run. The text is the title and description, an issue's acceptance, and an initiative's or a pursuit's "
            'summary. `N` or `#N` also matches record N'
        ),
    ] = None,
    kind: Annotated[Kind | None, Query(description='Only records of this kind')] = None,
    limit: RowLimit = None,
) -> list[schemas.RecordListed] | Response:
    """Records of every kind and every status, in this order.

    A record a word names by number comes first, then the unclosed, then the highest placed score
    with the unscored last, then the newest.

    No status is left out, because the record a reader remembers may be the one that closed. An
    idea has no status, so it lists among the unclosed. `Slate-Feed-Cursor` says where the change
    feed stood before the read, and the resource list carries it as `feed_cursor` too.
    """
    rows = listed_records(session, search, list(Kind) if kind is None else [kind], limit)
    if shape.asked:
        return with_feed_cursor(shape.resource(listed_record_resources(session, rows, zone, str(cursor))), response, cursor)
    return with_feed_cursor(rows, response, cursor)


@router.get('/placed-scores', response_model=schemas.PlacedScoreDays, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.PlacedScoreDays))
@versioned(reads={'audit_trail'}, clocks={Clock.DAY})
def read_placed_scores(
    session: DbSession, zone: RequestZone, window: TimeWindowQuery, selection: Fields
) -> schemas.PlacedScoreDays | Response:
    """Each open record's placed score at the end of each calendar day the window touches, replayed from the audit trail.

    `since` is required, because the read answers one score per day. `until` left out is now. The
    days are calendar days in `timezone`. A record shows where its placed score is set now or was
    written inside the window.
    """
    if window.since is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail='since is required, because the read answers one score per day'
        )
    return selection.answer(placed_score_days(session, zone, window.since, window.until or dt.datetime.now(dt.UTC)))


@router.get('/batch', response_model=RecordBatch, status_code=status.HTTP_200_OK)
@serves_resource(RecordResourceBatch)
@selects_resource_fields(*RECORD_KINDS)
@answers_untagged(because=SELDOM_UNCHANGED)
def read_batch(
    number: Annotated[
        list[str],
        Query(
            description=f'Each record to read, as `N` or `#N`, the parameter repeated once for each, up to {MOST_NUMBERS}',
            json_schema_extra={'maxItems': MOST_NUMBERS},
        ),
    ],
    session: DbSession,
    zone: RequestZone,
    shape: Shape,
    selection: Fields,
    tracer: RequestTracer,
    changes: ChangesQuery = None,
) -> RecordBatch | Response:
    """Several records in one request, each as `GET /records/{number}` answers it, in the order asked.

    `items` holds each record found, under the resource media type as its resource cut to `fields`.
    A retired number answers the record it leads to, whose item names the number as `asked_as`.
    `missing` names each number that holds no record, and `failed` each whose record failed to
    compose, with the error its read of one would have answered. A number asked twice answers once.
    More than the bound answers 422 `too_many_records`, and a ref naming no number 422 `not_a_record_number`.
    """
    if shape.asked:

        def resource(record: models.Record, asked_as: int | None, batch: BatchDerivations | None) -> RecordResource:
            return RecordResource(record_resource(session, record, zone, changes, selection.needs, batch, asked_as))

        resources = compose_batch(session, number, zone, selection.needs, resource, tracer)
        return shape.resource(RecordResourceBatch(items=resources.items, missing=resources.missing, failed=resources.failed))

    def default(
        record: models.Record, asked_as: int | None, batch: BatchDerivations | None
    ) -> IssueRecord | InitiativeRecord | IdeaRecord | PursuitRecord:
        return record_read(session, record, zone, batch, asked_as)

    reads = compose_batch(session, number, zone, EVERY_DERIVATION, default, tracer)
    return RecordBatch(items=reads.items, missing=reads.missing, failed=reads.failed)


def scored(session: Session, record: models.Record, scores: Scores) -> dict[str, Any]:
    """The record's score and estimates, which every kind but a pursuit carries beside its read."""
    return {'score': score_view(scores, record.number), 'estimate': record_estimates(session, record.number)}


@router.get('/{number}', response_model=RecordRead, status_code=status.HTTP_200_OK, responses=FEED_CURSOR_ANSWERED)
@serves_resource(RecordResource)
@selects_resource_fields(*RECORD_KINDS)
@answers_untagged(because=SELDOM_UNCHANGED)
def read_one(
    cursor: FeedCursorNow,
    number: str,
    session: DbSession,
    response: Response,
    zone: RequestZone,
    shape: Shape,
    selection: Fields,
    changes: ChangesQuery = None,
) -> RecordRead | Response:
    """The record holding `number`, as `N` or `#N`, with `kind` saying which read `record` is.

    Each kind's read is the one its own route answers, with the record's whole claim history. Under
    the resource media type it answers the record's resource, with its score, estimate and
    `changes` latest changes, an initiative's unclosed issues and a pursuit's initiatives. `fields`
    cuts it to the paths it names, and composes only what those paths read.
    `Slate-Feed-Cursor` says where the change feed stood before the read, under either media type.
    """
    record = resolve_record(session, number)
    name_record(record.number)
    asked_as = number_asked(session, number, record.number)
    if shape.asked:
        resource = RecordResource(record_resource(session, record, zone, changes, selection.needs, asked_as=asked_as))
        return with_feed_cursor(shape.resource(resource), response, cursor)
    return with_feed_cursor(record_read(session, record, zone, asked_as=asked_as), response, cursor)


def record_read(
    session: Session, record: models.Record, zone: str, batch: BatchDerivations | None = None, asked_as: int | None = None
) -> IssueRecord | InitiativeRecord | IdeaRecord | PursuitRecord:
    """The record as its kind's own route reads it, with its score and estimate where its kind has them.

    A batch read hands each item the `batch` it derived once for every item.
    """
    if record.kind == Kind.PURSUIT:
        pursuit = kind_row(session, models.Pursuit, record, batch)
        parts = None if batch is None else batch.parts[record.number]
        return PursuitRecord(number=record.number, record=pursuit_detail(session, pursuit, parts=parts), asked_as=asked_as)
    scores = batch.scores if batch is not None else score_all(session, calendar_now(zone)[1], zone)
    beside = scored(session, record, scores) | {'asked_as': asked_as}
    match record.kind:
        case Kind.ISSUE:
            if batch is None:
                issue = session.scalars(select(models.Issue).where(models.Issue.number == record.number)).one()
                detail = fresh_issue_detail(session, issue, zone, scores)
            else:
                detail = issue_detail(session, kind_row(session, models.Issue, record, batch), zone, scores, batch=batch)
            return IssueRecord(number=record.number, record=detail, **beside)
        case Kind.INITIATIVE:
            initiative = kind_row(session, models.Initiative, record, batch)
            return InitiativeRecord(number=record.number, record=initiative_detail(session, initiative, scores, batch=batch), **beside)
        case Kind.IDEA:
            idea = kind_row(session, models.Idea, record, batch)
            parts = None if batch is None else batch.parts[record.number]
            return IdeaRecord(number=record.number, record=idea_detail(session, idea, scores, parts=parts), **beside)
    raise ValueError(f'record {record.number} is of kind {record.kind}, which has no read')


@router.get('/{number}/changes', response_model=list[schemas.RecordChange], status_code=status.HTTP_200_OK)
@versioned(reads={'audit_trail'})
def read_changes(number: str, session: DbSession, limit: RowLimit = None) -> list[schemas.RecordChange]:
    """Every write to the record and to each row hanging off it, newest first, so `limit` keeps the latest."""
    record = resolve_record(session, number)
    name_record(record.number)
    return record_changes(session, record, limit)


def path_waiter(ref: str, session: DbSession) -> models.Issue | models.Initiative:
    """Resolve the `{ref}` segment: an issue or an initiative by number or UUID, or an initiative by name."""
    waiter = resolve_issue_or_initiative(session, ref)
    name_record(waiter.number)
    return waiter


WaiterFromPath = Annotated[models.Issue | models.Initiative, Depends(path_waiter)]
WaiterWritten = schemas.IssueWritten | schemas.InitiativeWritten


def waiter_written(session: Session, waiter: models.Issue | models.Initiative, zone: str, effects: WriteEffects) -> WaiterWritten:
    """Commit, then answer the waiter as its own kind's routes do."""
    session.commit()
    if isinstance(waiter, models.Issue):
        return effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, waiter, zone))
    session.refresh(waiter)
    return effects.answer(schemas.InitiativeWritten, initiative=counted(session, waiter))


@router.post('/{ref:path}/dependencies', response_model=WaiterWritten, status_code=status.HTTP_201_CREATED)
@serves_resource(RecordResourceWritten)
def add_dependency(
    waiter: WaiterFromPath,
    dependency: schemas.RecordDependencyCreate,
    session: DbSession,
    zone: RequestZone,
    effects: Effects,
    shape: Shape,
) -> WaiterWritten | Response:
    """Record that the issue or initiative `ref` names waits on another record.

    An issue waits on an issue it depends on, and `holds` says whether the edge holds its start or
    only its merge. An initiative waits on an initiative or an issue, and every unclosed issue in it
    is blocked while that record is open, so its wait takes no `merge`. An edge that would leave a
    record waiting on itself, through any mix of dependencies, parents and initiatives' waits, is
    refused with the loop it closes.
    """
    if isinstance(waiter, models.Issue):
        add_issue_dependency(session, waiter, dependency.depends_on, dependency.holds)
    else:
        add_initiative_wait(session, waiter, dependency.depends_on, dependency.holds)
    return shape.answer(waiter_written(session, waiter, zone, effects))


@router.delete('/{ref:path}/dependencies/{dep_id}', response_model=WaiterWritten, status_code=status.HTTP_200_OK)
@serves_resource(RecordResourceWritten)
def remove_dependency(
    waiter: WaiterFromPath, dep_id: str, session: DbSession, zone: RequestZone, effects: Effects, shape: Shape
) -> WaiterWritten | Response:
    """Remove the edge, answering the waiter with what it still waits on."""
    if isinstance(waiter, models.Issue):
        remove_issue_dependency(session, waiter, dep_id)
    else:
        remove_initiative_wait(session, waiter, dep_id)
    return shape.answer(waiter_written(session, waiter, zone, effects))


def path_checked(number: str, session: DbSession) -> models.Record:
    """Resolve the `{number}` segment to an issue or an initiative, as `N` or `#N`."""
    record = resolve_checked_record(session, number)
    name_record(record.number)
    return record


CheckedFromPath = Annotated[models.Record, Depends(path_checked)]


@router.get('/{number}/checks', response_model=list[schemas.RecordCheck], status_code=status.HTTP_200_OK)
@versioned()
def read_checks(record: CheckedFromPath, session: DbSession, limit: RowLimit = None) -> list[models.RecordCheck]:
    """Every check on the issue or initiative, latest first, so `limit` keeps the latest."""
    return checks_of(session, record.number, limit)


@router.post('/{number}/checks', response_model=schemas.RecordCheckWritten, status_code=status.HTTP_201_CREATED)
def add_one_check(
    record: CheckedFromPath, request: schemas.RecordCheckCreate, session: DbSession, caller: CurrentCaller, effects: Effects
) -> schemas.RecordCheckWritten:
    """Record what reading the issue or initiative against the world found, signed by the caller.

    A check clears the record's check request, and the answer names it.
    """
    check = add_check(session, record, request, caller_actor(caller), effects)
    session.commit()
    session.refresh(check)
    return effects.answer(schemas.RecordCheckWritten, check=schemas.RecordCheck.model_validate(check))


def check_request_written(session: Session, record: models.Record, effects: WriteEffects) -> schemas.CheckRequestWritten:
    session.commit()
    session.refresh(record)
    return effects.answer(schemas.CheckRequestWritten, number=record.number, check_request=check_request_of(record))


JudgedWritten = schemas.IssueWritten | schemas.InitiativeWritten | schemas.IdeaWritten


def judged_written(session: Session, record: models.Record, zone: str, effects: WriteEffects) -> JudgedWritten:
    """The judged record as its own kind's writes answer it, read after the commit, so its score counts the judgment."""
    match record.kind:
        case Kind.ISSUE:
            issue = session.scalars(select(models.Issue).where(models.Issue.number == record.number)).one()
            return effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone))
        case Kind.INITIATIVE:
            initiative = session.scalars(select(models.Initiative).where(models.Initiative.number == record.number)).one()
            return effects.answer(schemas.InitiativeWritten, initiative=counted(session, initiative))
    idea = session.scalars(select(models.Idea).where(models.Idea.number == record.number)).one()
    return effects.answer(schemas.IdeaWritten, idea=idea_view(session, idea))


@router.put('/{number}/benefit', response_model=schemas.BenefitWritten, status_code=status.HTTP_200_OK)
@serves_resource(RecordResourceWritten)
def judge_benefit(
    number: str, body: schemas.BenefitJudgment, session: DbSession, zone: RequestZone, effects: Effects, shape: Shape
) -> schemas.BenefitWritten | JudgedWritten | Response:
    """Judge what having the issue, initiative or idea done is worth per week, in the cost unit of the weights in force, and why.

    It replaces an earlier judgment. Under an upkeep pass the write is stamped and undone like the pass's other writes.
    Under the resource media type it answers the record as its kind's writes do, so `status` carries the new score.
    """
    record = resolve_record(session, number)
    name_record(record.number)
    judge(record, body, weights_in_force(session).unit, effects)
    session.commit()
    if shape.asked:
        return shape.answer(judged_written(session, record, zone, effects))
    session.refresh(record)
    return effects.answer(
        schemas.BenefitWritten,
        number=record.number,
        benefit_per_week=record.benefit_per_week,
        benefit_reason=record.benefit_reason,
        benefit_unit=record.benefit_unit,
    )


@router.put('/{number}/check-request', response_model=schemas.CheckRequestWritten, status_code=status.HTTP_200_OK)
def request_one_check(
    record: CheckedFromPath, request: schemas.CheckRequestCreate, session: DbSession, caller: CurrentCaller, effects: Effects
) -> schemas.CheckRequestWritten:
    """Mark the issue or initiative to be checked next, ahead of its interval, until a check lands on it or the mark is withdrawn."""
    request_check(record, request, caller_actor(caller), effects)
    return check_request_written(session, record, effects)


@router.delete('/{number}/check-request', response_model=schemas.CheckRequestWritten, status_code=status.HTTP_200_OK)
def withdraw_one_check_request(record: CheckedFromPath, session: DbSession, effects: Effects) -> schemas.CheckRequestWritten:
    """Withdraw the mark, leaving the record due at its interval."""
    withdraw_check_request(record, effects)
    return check_request_written(session, record, effects)
