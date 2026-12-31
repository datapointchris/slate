import datetime as dt
from typing import Annotated
from typing import Any
from typing import Literal

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.callers import signer_named_or_caller
from slate.api.exceptions import Refusal
from slate.api.field_selection import IDEA
from slate.api.field_selection import INITIATIVE
from slate.api.field_selection import ISSUE
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import selects_answer_fields
from slate.api.field_selection import selects_resource_fields
from slate.api.oidc_auth import ScopedClient
from slate.api.read_declarations import SELDOM_UNCHANGED
from slate.api.read_declarations import Clock
from slate.api.read_declarations import answers_untagged
from slate.api.read_declarations import versioned
from slate.api.request_zone import RequestZone
from slate.api.resource_answers import ChangesQuery
from slate.api.resource_answers import Shape
from slate.api.resource_answers import serves_resource
from slate.api.time_window import TimeWindowQuery
from slate.config import Settings
from slate.config import get_settings
from slate.database.writer_settings import STAMP
from slate.models.initiative import TERMINAL_INITIATIVE_STATUSES
from slate.models.record import Kind
from slate.models.record_lifecycle import ACTIVE
from slate.models.upkeep_pass import PASS_STAMP
from slate.models.worklog import ReviewedStep
from slate.schemas.resource import InitiativeProgressResourceList
from slate.schemas.resource import InitiativeResource
from slate.schemas.resource import InitiativeResourceList
from slate.schemas.resource import InitiativeResourceWritten
from slate.services.claims import end_with_record
from slate.services.idea_folds import name_folded_rows
from slate.services.initiative_board import initiative_board
from slate.services.initiative_board import initiative_board_text
from slate.services.initiative_folds import fold_initiative
from slate.services.initiative_progress import initiatives_progress
from slate.services.initiative_views import IssueCounts
from slate.services.initiative_views import counted
from slate.services.initiative_views import initiative_detail
from slate.services.initiative_views import initiative_views
from slate.services.initiative_views import issue_count_columns
from slate.services.initiatives import new_initiative
from slate.services.initiatives import refuse_number_shaped_name
from slate.services.initiatives import refuse_routed_name
from slate.services.initiatives import work_order
from slate.services.issue_groupings import initiative_scenarios
from slate.services.likely_duplicates import warn_likely_duplicates
from slate.services.plan_overlaps import shared_paths_in_cut
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.record_deletes import delete_record
from slate.services.record_deletes import name_initiative_delete
from slate.services.record_groupings import GroupingsQuery
from slate.services.record_groupings import narrowed_to_groupings
from slate.services.record_lifecycle import INITIATIVE_LIFECYCLE
from slate.services.record_lookup import number_asked
from slate.services.record_lookup import resolve_initiative
from slate.services.record_pins import clear_pin_on_close
from slate.services.record_pins import pin_record
from slate.services.record_pins import unpin_record
from slate.services.record_pursuits import resolve_pursuits
from slate.services.record_pursuits import set_record_pursuits
from slate.services.record_refs import link_refs
from slate.services.record_summaries import record_summaries
from slate.services.record_tags import resolve_tags
from slate.services.record_tags import set_record_tags
from slate.services.resources import record_of
from slate.services.resources import record_resource
from slate.services.row_limit import PAGE_ROWS_MAX
from slate.services.row_limit import PageLimit
from slate.services.row_limit import RowLimit
from slate.services.row_limit import apply_row_limit
from slate.services.row_pages import PAGE_ANSWERED
from slate.services.row_pages import PageToken
from slate.services.row_pages import page_of
from slate.services.row_pages import with_page
from slate.services.step_recommendations import initiative_step_recommendations
from slate.services.step_recommendations import outcome_view
from slate.services.step_recommendations import record_step_outcome
from slate.services.steps_not_planned import set_steps_not_planned
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffects
from slate.tracing.named_work import name_record

logger = structlog.get_logger()


router = APIRouter()

InitiativeSort = Literal['score', 'open', 'newest']
SlateSettings = Annotated[Settings, Depends(get_settings)]

InitiativeStatusQuery = Annotated[
    str,
    Query(alias='status', description="An initiative status, or 'all'. Finished initiatives are hidden by default."),
]


def path_initiative(id: str, session: DbSession) -> models.Initiative:
    """Resolve the `{id}` segment through `resolve_initiative`, which names the forms it accepts.

    The segment is a path, not a single segment, because a name may hold a
    slash: the client escapes it, and the path is decoded before routing.
    A name `ROUTED_NAMES` holds is refused, because a route reaches its path
    first.
    """
    initiative = resolve_initiative(session, id)
    name_record(initiative.number)
    return initiative


InitiativeFromPath = Annotated[models.Initiative, Depends(path_initiative)]


@router.get('', response_model=list[schemas.Initiative], status_code=status.HTTP_200_OK, responses=PAGE_ANSWERED)
@serves_resource(InitiativeResourceList)
@selects_resource_fields(INITIATIVE, always=EVERY_DERIVATION)
@versioned(clocks={Clock.DAY, Clock.HELD_FOR, Clock.ENDS})
def read_many(
    session: DbSession,
    request: Request,
    response: Response,
    groupings: GroupingsQuery,
    shape: Shape,
    selection: Fields,
    initiative_status: InitiativeStatusQuery = 'active',
    sort: Annotated[
        InitiativeSort,
        Query(description='score: the order the queue takes them in. open: most unclosed issues first. newest: latest started first.'),
    ] = 'score',
    limit: PageLimit = PAGE_ROWS_MAX,
    page_token: PageToken = None,
):
    """Active initiatives, then someday, completed and dropped ones, each status in `sort`'s order, a page at a time.

    Finished ones come latest first whatever the sort. An unscored initiative
    sorts after every scored one, as it does in the queue. `X-Total-Count` counts every
    match, and `Link` rel="next" reads the next page.
    """
    counts = issue_count_columns()
    open_count = counts[1]
    orders: dict[str, tuple[ColumnElement[Any], ...]] = {
        'score': work_order(),
        'open': (open_count.desc(), *work_order()),
        'newest': (models.Initiative.created_ts.desc(),),
    }
    query = (
        select(models.Initiative, *counts)
        .outerjoin(models.Issue, models.Issue.initiative_id == models.Initiative.id)
        .group_by(models.Initiative.id)
        .order_by(*INITIATIVE_LIFECYCLE.listing_order(*orders[sort]))
    )
    query = narrowed_to_groupings(query, Kind.INITIATIVE, groupings, session)
    rows = session.execute(INITIATIVE_LIFECYCLE.narrowed_to_status(query, initiative_status, session)).all()
    page = page_of([row[0].id for row in rows], limit, page_token)
    shown = [(row[0], IssueCounts.of(row)) for row in rows[page.start : page.end]]
    return with_page(shape.answer(initiative_views(session, shown)), request, response, page)


@router.post('', response_model=schemas.InitiativeWritten, status_code=status.HTTP_201_CREATED)
@serves_resource(InitiativeResourceWritten)
def create(initiative: schemas.InitiativeCreate, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape):
    """Create an initiative last in the queue with its refs, warning about each open record whose title reads like its name."""
    db_obj = new_initiative(session, initiative, effects)
    name_record(db_obj.number)
    link_refs(session, db_obj.number, initiative.refs, None, caller_actor(caller), effects)
    warn_likely_duplicates(session, db_obj.number, db_obj.name, (), effects)
    session.commit()
    session.refresh(db_obj)
    return shape.answer(effects.answer(schemas.InitiativeWritten, initiative=counted(session, db_obj)))


@router.post('/{id:path}/pin', response_model=schemas.InitiativeWritten, status_code=status.HTTP_200_OK)
@serves_resource(InitiativeResourceWritten)
def pin(
    initiative: InitiativeFromPath, request: schemas.RecordPin, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape
):
    """Hold this initiative and its issues ahead of every score, a person's choice alone, until unpinned, finished or shelved."""
    if initiative.status != 'active':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'#{initiative.number} is a {initiative.status} initiative, so the queue has no place to pin. Reopen it first.',
        )
    pin_record(session, initiative.record, request, caller_actor(caller), effects)
    session.commit()
    session.refresh(initiative)
    return shape.answer(effects.answer(schemas.InitiativeWritten, initiative=counted(session, initiative)))


@router.delete('/{id:path}/pin', response_model=schemas.InitiativeWritten, status_code=status.HTTP_200_OK)
@serves_resource(InitiativeResourceWritten)
def unpin(initiative: InitiativeFromPath, session: DbSession, effects: Effects, shape: Shape):
    """Return this initiative to the place its placed score gives it."""
    unpin_record(initiative.record, effects)
    session.commit()
    session.refresh(initiative)
    return shape.answer(effects.answer(schemas.InitiativeWritten, initiative=counted(session, initiative)))


# Ahead of `read_one`, whose `{id:path}` would otherwise read each of these paths as a name. `refuse_routed_name` keeps it from being one.
@router.post('/{id:path}/refs', response_model=schemas.InitiativeWritten, status_code=status.HTTP_200_OK)
@serves_resource(InitiativeResourceWritten)
def link(
    initiative: InitiativeFromPath,
    request: schemas.RecordRefsLink,
    session: DbSession,
    caller: CurrentCaller,
    effects: Effects,
    shape: Shape,
):
    """Link each ref. A ref already linked keeps its note and linker, and the answer warns."""
    linker = signer_named_or_caller(caller, request.linked_by, Refusal.SCOPED_CLIENT_LINKS_REFS_AS_ITSELF)
    link_refs(session, initiative.number, request.refs, request.note, linker, effects)
    session.commit()
    session.refresh(initiative)
    return shape.answer(effects.answer(schemas.InitiativeWritten, initiative=counted(session, initiative)))


@router.post('/{id:path}/fold', response_model=schemas.InitiativeWritten, status_code=status.HTTP_200_OK)
@serves_resource(InitiativeResourceWritten)
def fold(id: str, request: schemas.InitiativeFold, session: DbSession, caller: CurrentCaller, effects: Effects, shape: Shape):
    """Fold this initiative into the one `into` names, in one transaction, and answer the target.

    Its issues, documents and artifacts move to the target, and its number then leads there. What it waited on
    and what waited on it move to the target, as does every row on its number, as an idea's fold
    moves them. `holder`'s claim on it moves to the target. For a service client, or any caller
    under an upkeep pass, an initiative holding a pitch or a design document answers 409
    `upkeep_fold_of_a_shaped_initiative`, because only a person folds a shaped one. `slate upkeep
    undo` puts back the issues, documents and artifacts.
    """
    only_unshaped = isinstance(caller, ScopedClient) or str(session.info.get(STAMP) or '').startswith(PASS_STAMP)
    actor = caller_actor(caller)
    holder = signer_named_or_caller(caller, request.holder, Refusal.SCOPED_CLIENT_CLAIMS_AS_ITSELF)
    folded = fold_initiative(session, id, request.into, actor, holder, only_unshaped, dt.datetime.now(dt.UTC), effects)
    name_record(folded.folded)
    name_folded_rows(folded.rows, effects)
    session.commit()
    target = session.scalars(select(models.Initiative).where(models.Initiative.number == folded.into)).one()
    return shape.answer(effects.answer(schemas.InitiativeWritten, initiative=counted(session, target)))


@router.get('/board', response_model=schemas.InitiativeBoard, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.InitiativeBoard))
@versioned(clocks={Clock.DAY, Clock.HELD_FOR, Clock.ENDS})
def read_board(session: DbSession, zone: RequestZone, selection: Fields, initiative_status: InitiativeStatusQuery = 'active'):
    """Every initiative's counts, closes and slim issue rows, with their rollups overall and per band, cheap enough to poll."""
    return selection.answer(initiative_board(session, initiative_status, zone))


@router.get('/board/text', response_model=schemas.InitiativeBoardText, status_code=status.HTTP_200_OK)
@versioned()
def read_board_text(session: DbSession, initiative_status: InitiativeStatusQuery = 'active'):
    """Each board initiative's summary and description, and an excerpt of each of its issues, apart so a board's poll never carries them."""
    return initiative_board_text(session, initiative_status)


@router.get('/progress', response_model=list[schemas.InitiativeProgress], status_code=status.HTTP_200_OK)
@serves_resource(InitiativeProgressResourceList)
@selects_resource_fields(INITIATIVE, ISSUE, IDEA, always=EVERY_DERIVATION)
@answers_untagged(because=SELDOM_UNCHANGED)
def read_progress(
    session: DbSession,
    zone: RequestZone,
    window: TimeWindowQuery,
    shape: Shape,
    selection: Fields,
    initiative: Annotated[
        list[str] | None,
        Query(description='An initiative by any reference GET /initiatives/{id} accepts, repeated for several. Omitted, every active one.'),
    ] = None,
    limit: RowLimit = None,
):
    """Each initiative's progress: its issues counted in one state, those under way and blocked, the queue's head, its closes and totals.

    The initiatives named come in the order named, and with none named every active one comes in
    the order to work them. The window narrows only the closes, and a bound it leaves out leaves
    that end open. The totals cover each initiative's whole life.
    """
    if initiative:
        initiatives = [resolve_initiative(session, ref) for ref in initiative]
        initiatives = initiatives if limit is None else initiatives[:limit]
        if len(initiatives) == 1:
            name_record(initiatives[0].number)
    else:
        active = select(models.Initiative).where(models.Initiative.status == 'active').order_by(*work_order())
        initiatives = list(session.scalars(apply_row_limit(active, limit)).all())
    return shape.answer(initiatives_progress(session, initiatives, zone, window))


@router.get('/shared-paths', response_model=schemas.SharedPaths, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.SharedPaths))
@versioned()
def read_shared_paths(
    session: DbSession,
    selection: Fields,
    pursuit: Annotated[
        str | None, Query(description="A pursuit's number or exact name: its active initiatives in place of the default cut")
    ] = None,
):
    """Which plans in a cut of the active initiatives change the same files, every open issue of each counted, ready or blocked.

    The default cut is every claimed active initiative, then the unclaimed ones that come next in
    the queue's order of initiatives. Two plans share each `<repo>:<path>` that `meeting` finds
    between their open issues in either direction, as `slate next`'s overlaps do.
    """
    return selection.answer(shared_paths_in_cut(session, dt.datetime.now(dt.UTC), pursuit))


@router.get('/{id:path}/steps', response_model=schemas.InitiativeStepRecommendations, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.InitiativeStepRecommendations))
@versioned(reads={'span_hour_amounts'})
def read_steps(initiative: InitiativeFromPath, session: DbSession, settings: SlateSettings, selection: Fields):
    """What each planning step's review caught on initiatives like this one, beside the rule that decides."""
    return selection.answer(initiative_step_recommendations(session, initiative, settings.steps.rule))


@router.get('/{id:path}/scenarios', response_model=schemas.InitiativeScenarios, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.InitiativeScenarios))
@versioned(reads={'span_hour_amounts'})
def read_scenarios(initiative: InitiativeFromPath, session: DbSession, selection: Fields):
    """Each grouping of the initiative's open issues priced at the cost rates in force, the cheapest first.

    The rows are the issues as filed, each pair that a dependency joins merged, and each issue split in two. Each
    prices every issue it files: a session's start, its expected compactions, and a review round where it lands
    through one. `unpriced` says why no row has a total, as before any cost rates are pushed.
    """
    return selection.answer(initiative_scenarios(session, initiative))


@router.put('/{id:path}/steps/{step}/outcome', response_model=schemas.StepOutcomeWritten, status_code=status.HTTP_200_OK)
def write_step_outcome(
    initiative: InitiativeFromPath,
    step: ReviewedStep,
    request: schemas.StepOutcomeWrite,
    session: DbSession,
    caller: CurrentCaller,
    effects: Effects,
):
    """Record how many of the step's review points were accepted, changed and rejected. A later write replaces them.

    `build` records none, because a pull request's review judges each of the build's issues.
    """
    outcome = record_step_outcome(session, initiative, step, request, caller_actor(caller))
    session.commit()
    session.refresh(outcome)
    return effects.answer(schemas.StepOutcomeWritten, outcome=outcome_view(outcome))


@router.get('/{id:path}', response_model=schemas.InitiativeDetail, status_code=status.HTTP_200_OK)
@serves_resource(InitiativeResource)
@selects_resource_fields(INITIATIVE)
@versioned(reads={'audit_trail', 'record_estimates', 'record_estimate_kinds'}, clocks={Clock.DAY, Clock.HELD_FOR, Clock.ENDS})
def read_one(
    id: str,
    initiative: InitiativeFromPath,
    session: DbSession,
    zone: RequestZone,
    shape: Shape,
    selection: Fields,
    changes: ChangesQuery = None,
):
    """Under the resource media type, the initiative whole, as `GET /records/{number}` answers it, or the fields that `fields` names."""
    if shape.asked:
        return shape.resource(
            record_resource(
                session,
                record_of(session, initiative.number),
                zone,
                changes,
                selection.needs,
                asked_as=number_asked(session, id, initiative.number),
            )
        )
    return initiative_detail(session, initiative)


def apply_status_transition(
    initiative: models.Initiative, update_data: dict, session: Session, effects: WriteEffects, *, signed_in: str
) -> None:
    """Stamp `closed_ts` on the move into a terminal status, and clear it and the reason on any other move.

    The move into a terminal status also ends the initiative's claim as that
    status, named in `effects`. `someday` is open work set aside, so it clears
    them as `active` does.
    """
    new_status = update_data.get('status')
    reason = update_data.get('status_reason', initiative.status_reason)
    if new_status is None:
        INITIATIVE_LIFECYCLE.require_reason_when_dropped(initiative.status, reason)
        return
    INITIATIVE_LIFECYCLE.validate_status(new_status, session)
    INITIATIVE_LIFECYCLE.require_reason_when_dropped(new_status, reason)
    if new_status != ACTIVE:
        clear_pin_on_close(initiative, new_status, effects)
    if new_status not in TERMINAL_INITIATIVE_STATUSES:
        update_data['status_reason'] = None
        update_data['closed_ts'] = None
    elif new_status != initiative.status:
        now = dt.datetime.now(dt.UTC)
        update_data['closed_ts'] = now
        end_with_record(session, initiative.number, new_status, now, signed_in, effects)


@router.patch('/{id:path}', response_model=schemas.InitiativeWritten, status_code=status.HTTP_200_OK)
@serves_resource(InitiativeResourceWritten)
@selects_resource_fields(INITIATIVE)
def update(
    initiative: InitiativeFromPath,
    update: schemas.InitiativeUpdate,
    session: DbSession,
    caller: CurrentCaller,
    effects: Effects,
    shape: Shape,
    selection: Fields,
):
    """Change the fields the body names. Under the resource media type, `fields` cuts the answer and composes only what it names."""
    update_data = update.model_dump(exclude_unset=True)
    if 'name' in update_data:
        refuse_number_shaped_name(update_data['name'])
        refuse_routed_name(update_data['name'])
    resulting_status = update_data.get('status', initiative.status)
    resulting_name = update_data.get('name', initiative.name)
    INITIATIVE_LIFECYCLE.ensure_edit_name_available(session, initiative, resulting_status, resulting_name)
    if 'tags' in update_data:
        set_record_tags(session, initiative.number, resolve_tags(session, update_data.pop('tags')))
    if 'pursuits' in update_data:
        set_record_pursuits(session, initiative.number, resolve_pursuits(session, update_data.pop('pursuits')), effects)
    if 'not_planned_steps' in update_data:
        set_steps_not_planned(session, initiative.id, update_data.pop('not_planned_steps'))
    apply_status_transition(initiative, update_data, session, effects, signed_in=caller_actor(caller))
    for attr, value in update_data.items():
        setattr(initiative, attr, value)
    session.commit()
    session.refresh(initiative)
    return shape.answer(effects.answer(schemas.InitiativeWritten, initiative=counted(session, initiative, needed=selection.needs)))


@router.delete('/{id:path}', response_model=schemas.RecordDeleted, status_code=status.HTTP_200_OK)
def delete(initiative: InitiativeFromPath, session: DbSession, caller: CurrentCaller, effects: Effects):
    """Delete the initiative's record, and the initiative and its claims with it. Its issues stay, each its own slot.

    The answer names each claim it took and each issue it left in no initiative.
    """
    deleted = record_summaries(session, [initiative.number])[initiative.number]
    name_initiative_delete(session, initiative, caller_actor(caller), dt.datetime.now(dt.UTC), effects)
    delete_record(session, initiative.number)
    session.commit()
    logger.info('initiative_deleted', number=deleted.number)
    return effects.answer(schemas.RecordDeleted, deleted=deleted)
