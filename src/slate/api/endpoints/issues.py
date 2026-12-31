import datetime as dt
from collections.abc import Sequence
from typing import Annotated
from typing import NamedTuple
from uuid import UUID

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.callers import signer_named_or_caller
from slate.api.client_scopes import ISSUES_CLOSE
from slate.api.client_scopes import PINS_CARRY
from slate.api.client_scopes import RECORDS_PLAN
from slate.api.client_scopes import RECORDS_RECHECK
from slate.api.exceptions import ForbiddenException
from slate.api.exceptions import Refusal
from slate.api.field_selection import ISSUE
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import selects_answer_fields
from slate.api.field_selection import selects_resource_fields
from slate.api.oidc_auth import ScopedClient
from slate.api.read_declarations import SELDOM_UNCHANGED
from slate.api.read_declarations import answers_untagged
from slate.api.read_declarations import versioned
from slate.api.request_zone import RequestZone
from slate.api.resource_answers import ChangesQuery
from slate.api.resource_answers import Shape
from slate.api.resource_answers import serves_resource
from slate.api.time_window import TimeWindowQuery
from slate.config import Settings
from slate.config import get_settings
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.issue import ISSUE_STATUSES
from slate.models.record import Kind
from slate.schemas.issue import IN_AN_INITIATIVE_TAKES_ITS_PURSUITS
from slate.schemas.issue import IssuePath
from slate.schemas.ready_filter import AUTOFIXABLE_FILTER
from slate.schemas.record_scores import BAND_FILTER
from slate.schemas.record_scores import Band
from slate.schemas.resource import IssueResource
from slate.schemas.resource import IssueResourceList
from slate.schemas.resource import IssueResourceWritten
from slate.services.claims import end_with_record
from slate.services.footprint import apply_footprint_edit
from slate.services.footprint import footprint_edit
from slate.services.issue_filters import apply_label_filter
from slate.services.issue_filters import apply_path_filter
from slate.services.issue_filters import apply_repo_filter
from slate.services.issue_filters import autofixable_filtered
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import ISSUE_LOAD_OPTIONS
from slate.services.issue_views import calendar_now
from slate.services.issue_views import fresh_issue_detail
from slate.services.issue_views import issue_views
from slate.services.issue_views import list_order
from slate.services.issues import ensure_initiative_open
from slate.services.issues import ensure_parent_open
from slate.services.issues import new_issue
from slate.services.issues import set_labels
from slate.services.issues import unprocessable
from slate.services.plan_overlaps import warn_open_issues_sharing_paths
from slate.services.queue_moves import move_in_queue
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.record_deletes import delete_record
from slate.services.record_deletes import name_issue_delete
from slate.services.record_dependencies import add_issue_dependency
from slate.services.record_dependencies import remove_issue_dependency
from slate.services.record_groupings import GroupingsQuery
from slate.services.record_groupings import narrowed_to_groupings
from slate.services.record_lists import search_terms
from slate.services.record_lists import terms_match
from slate.services.record_lookup import number_asked
from slate.services.record_lookup import resolve_initiative
from slate.services.record_lookup import resolve_issue
from slate.services.record_pins import clear_pin_on_close
from slate.services.record_pins import pin_record
from slate.services.record_pins import unpin_record
from slate.services.record_pursuits import drop_issue_pursuits
from slate.services.record_pursuits import resolve_pursuits
from slate.services.record_pursuits import set_record_pursuits
from slate.services.record_refs import link_refs
from slate.services.record_scores import effective_band
from slate.services.record_scores import score_all
from slate.services.record_summaries import record_summaries
from slate.services.record_tags import resolve_tags
from slate.services.record_tags import set_record_tags
from slate.services.resources import record_of
from slate.services.resources import record_resource
from slate.services.row_limit import PAGE_ROWS_MAX
from slate.services.row_limit import PageLimit
from slate.services.row_pages import PAGE_ANSWERED
from slate.services.row_pages import PageToken
from slate.services.row_pages import in_key_order
from slate.services.row_pages import page_of
from slate.services.row_pages import with_page
from slate.services.step_recommendations import issue_steps
from slate.services.time_window import apply_time_window
from slate.services.vocabulary import validate_lookup
from slate.services.wait_cycles import read_wait_graph
from slate.services.wait_cycles import refuse_wait_loop
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects
from slate.tracing.named_work import name_record

logger = structlog.get_logger()


router = APIRouter()

# Not a status, so it is not in the lookup table: `all` is the absence of the
# filter, and storing it would make it assignable to an issue.
ALL_STATUSES = 'all'


def path_issue(id: str, session: DbSession) -> models.Issue:
    """Resolve the `{id}` segment, which is a UUID or an issue number."""
    issue = resolve_issue(session, id)
    name_record(issue.number)
    return issue


IssueFromPath = Annotated[models.Issue, Depends(path_issue)]


def refuse_loop_on_change(
    session: Session, issue: models.Issue, joined: models.Initiative | None, adopted_by: models.Issue | None, reopened: list[int]
) -> None:
    """Refuse moving `issue` into `joined` or under `adopted_by`, or reopening `reopened`, where that closes a wait loop.

    The graph is read as the database holds it, since the session never autoflushes, and the change
    is applied to it there. Every edge the change adds touches `issue`, the new parent or a reopened
    issue, so a loop it closes runs through one of them.
    """
    if joined is None and adopted_by is None and not reopened:
        return
    graph = read_wait_graph(session)
    if joined is not None:
        graph.set_initiative(issue.number, joined.number)
    if adopted_by is not None:
        graph.set_parent(issue.number, adopted_by.number)
    for number in reopened:
        graph.reopen(number)
    refuse_wait_loop(graph, *([] if adopted_by is None else [adopted_by.number]), issue.number, *reopened)


def reopen_completed_ancestors(issue: models.Issue, now: dt.datetime, effects: WriteEffects) -> list[int]:
    """Return each completed ancestor to open, because a completed issue never holds open work, and answer their numbers."""
    reopened = []
    parent = issue.parent
    while parent is not None and parent.status == 'completed':
        reopened.append(parent.number)
        parent.status = 'open'
        parent.closed_ts = None
        parent.closed_by = None
        parent.updated_ts = now
        effects.did(
            WriteEffectCode.ANCESTOR_REOPENED,
            f'Reopened #{parent.number}, because its descendant #{issue.number} reopened and a completed issue holds no open work.',
            parent.number,
        )
        parent = parent.parent
    return reopened


def numbered(issues: list[models.Issue]) -> str:
    return ', '.join(f'#{issue.number}' for issue in sorted(issues, key=lambda issue: issue.number))


def resulting_duplicate(session: Session, issue: models.Issue, update_data: dict, target: str) -> UUID | None:
    """The duplicate link the issue ends up with: what was sent, else what it had if it stays canceled."""
    if 'duplicate_of' not in update_data:
        return issue.duplicate_of_id if target == 'canceled' else None
    ref = update_data.pop('duplicate_of')
    if ref is None:
        return None
    if target != 'canceled':
        raise unprocessable('duplicate_of is set only on a canceled issue. Send status canceled with it.')
    duplicate = resolve_issue(session, ref)
    if duplicate.id == issue.id:
        raise unprocessable('An issue cannot duplicate itself')
    return duplicate.id


def resulting_reason(issue: models.Issue, update_data: dict, target: str) -> str | None:
    """The cancel reason the issue ends up with. Only a canceled issue keeps one."""
    if 'status_reason' not in update_data:
        return issue.status_reason if target == 'canceled' else None
    reason = update_data.pop('status_reason')
    if reason is not None and target != 'canceled':
        raise unprocessable('status_reason records why an issue was canceled. Send status canceled with it.')
    return reason


class StatusChange(NamedTuple):
    closing: bool
    reopened: list[int]


def apply_status_transition(
    session: Session, issue: models.Issue, update_data: dict, now: dt.datetime, effects: WriteEffects, *, signed_in: str
) -> StatusChange:
    """Validate a status change and apply everything it implies to the issue's row, in one place.

    Closing stamps `closed_ts` and `closed_by`, and answers `closing`, so the caller
    ends the issue's claim as the status it reached. `closed_by` is the actor
    the caller named, else `signed_in`, because a token is the user's whichever
    session or worker holds it. A move between two closed statuses keeps both
    stamps. Reopening clears them, the reason and any duplicate link, and
    reopens each completed ancestor, named in `effects`. `reopened` holds the
    issue and each ancestor a reopen returned to open. The CHECK constraints
    refuse each of these states too; this exists so a caller gets a 4xx naming
    the problem.
    """
    new_status = update_data.pop('status', None)
    if new_status is not None:
        validate_lookup(session, models.IssueStatus, new_status, 'issue status')
    target = new_status or issue.status

    closer = update_data.pop('closed_by', None)
    closing = target in CLOSED_ISSUE_STATUSES and not issue.is_closed
    if closer is not None and not closing:
        raise unprocessable('closed_by records who closes an issue. Send it with the status that closes an open one.')

    duplicate_id = resulting_duplicate(session, issue, update_data, target)
    reason = resulting_reason(issue, update_data, target)
    if target == 'canceled' and not reason and duplicate_id is None:
        raise unprocessable('Canceling an issue requires a reason, or the issue it duplicates.')

    if target == 'completed' and issue.status != 'completed':
        open_children = [child for child in issue.children if not child.is_closed]
        if open_children:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'#{issue.number} still has open children: {numbered(open_children)}. Close them first.',
            )

    reopened = []
    if target in CLOSED_ISSUE_STATUSES:
        if closing:
            issue.closed_ts = now
            issue.closed_by = closer or signed_in
            clear_pin_on_close(issue, target, effects)
    else:
        if issue.is_closed:
            reopened = [issue.number, *reopen_completed_ancestors(issue, now, effects)]
        issue.closed_ts = None
        issue.closed_by = None
    issue.status = target
    issue.status_reason = reason
    issue.duplicate_of_id = duplicate_id
    return StatusChange(closing=closing, reopened=reopened)


def refuse_a_priority_filter(request: Request) -> None:
    """Refuse the `priority` filter that an older CLI sends, rather than answer every issue as if each matched it."""
    if 'priority' in request.query_params:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail='No issue carries a priority to filter on. Filter by `band`, the band of its effective score.',
        )


@router.get(
    '',
    response_model=list[schemas.Issue],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(refuse_a_priority_filter)],
    responses=PAGE_ANSWERED,
)
@serves_resource(IssueResourceList)
@selects_resource_fields(ISSUE, always=EVERY_DERIVATION)
@answers_untagged(because=SELDOM_UNCHANGED)
def read_many(
    session: DbSession,
    request: Request,
    response: Response,
    zone: RequestZone,
    window: TimeWindowQuery,
    groupings: GroupingsQuery,
    shape: Shape,
    selection: Fields,
    issue_status: str | None = Query(
        None,
        alias='status',
        description="An issue status, or 'all'. Omitted, every issue not yet completed or canceled.",
    ),
    repo: str | None = Query(None, description='A repo name, or an empty string for issues on no repo'),
    paths: Annotated[
        list[IssuePath] | None,
        Query(
            alias='path',
            description='A file or directory in `repo`, repeatable: the issues whose footprint there names a path that meets one. '
            'A directory meets everything under it, and a member naming no path meets nothing',
        ),
    ] = None,
    type: str | None = Query(None, description='An issue type'),
    label: str | None = Query(None, description='A label slug'),
    initiative: str | None = Query(None, description='An initiative, by any reference GET /initiatives/{id} accepts'),
    parent: str | None = Query(None, description='A parent issue number or UUID: its children'),
    band: Annotated[Band | None, Query(description=BAND_FILTER)] = None,
    closed_by: str | None = Query(None, description="Issues whose closer starts with this, such as 'claude-code/'"),
    search: str | None = Query(
        None,
        description='Words that must each appear in the title, description or acceptance, in any order, and double-quoted '
        'phrases that must each appear as one run. `N` or `#N` also matches issue N',
    ),
    blocked: bool | None = Query(None, description='True for issues waiting on an unclosed dependency, false for the rest'),
    autofixable: bool | None = Query(None, description=AUTOFIXABLE_FILTER),
    limit: PageLimit = PAGE_ROWS_MAX,
    page_token: PageToken = None,
):
    """List issues, unclosed work first in queue order, closed work after it, a page at a time.

    Queue order sorts a roadmap's current phase first, then by placed score. Off the roadmap, an
    unscored issue lists after every scored one. Completed and canceled issues accumulate without bound, so the
    default leaves them out. The window narrows on `closed_ts`, the one date that
    records an issue finishing rather than being edited. Blocked and the band are
    derived on every read, so each narrows after the query and before the limit.
    A closed issue has no score, so it reads `unscored`.

    `closed_by` matches a prefix because an actor's prefix is its kind, so
    `claude-code/` reads every attended session's closes.

    The order and every filter read only light columns, so only the page's issues load whole.
    `X-Total-Count` counts every match, and `Link` rel="next" reads the next page.

    Each resource carries every estimate of its issue only where `fields` selects `status.estimate`.
    """
    query = select(
        models.Issue.id,
        models.Issue.number,
        models.Issue.placed_score,
        models.Issue.status,
        models.Issue.closed_ts,
        models.Issue.autofix,
        models.Issue.initiative_id,
        models.Issue.parent_id,
    )
    if issue_status is None:
        query = query.where(models.Issue.status.not_in(CLOSED_ISSUE_STATUSES))
    elif issue_status != ALL_STATUSES:
        validate_lookup(session, models.IssueStatus, issue_status, 'issue status', extra=(ALL_STATUSES,))
        query = query.where(models.Issue.status == issue_status)
    if type is not None:
        validate_lookup(session, models.IssueType, type, 'issue type')
        query = query.where(models.Issue.type == type)
    narrowed_to: models.Initiative | models.Issue | None = None
    if initiative is not None:
        narrowed_to = resolve_initiative(session, initiative)
        query = query.where(models.Issue.initiative_id == narrowed_to.id)
    if parent is not None:
        # A parent narrows further than an initiative, so it is the record named.
        narrowed_to = resolve_issue(session, parent)
        query = query.where(models.Issue.parent_id == narrowed_to.id)
    if narrowed_to is not None:
        name_record(narrowed_to.number)
    if closed_by:
        query = query.where(models.Issue.closed_by.startswith(closed_by, autoescape=True))
    searched = (models.Issue.title, models.Issue.description, models.Issue.acceptance)
    query = query.where(*terms_match(search_terms(search), models.Issue.number, searched, {}))
    query = apply_repo_filter(query, repo)
    if paths:
        if not repo:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail='A path names a file or directory in one repo, so `path` needs `repo`.',
            )
        query = apply_path_filter(query, session, repo, paths)
    query = apply_label_filter(query, label, session)
    query = narrowed_to_groupings(query, Kind.ISSUE, groupings, session)
    query = apply_time_window(query, models.Issue.closed_ts, window, zone=None)

    now = calendar_now(zone)[1]
    readiness = measure_readiness(session, now, zone)
    scores = score_all(session, now, zone)
    listed = sorted(session.execute(query).all(), key=list_order(readiness))
    if blocked is not None:
        listed = [row for row in listed if (row.id in readiness.blocked) == blocked]
    if band is not None:
        listed = [row for row in listed if effective_band(scores, row.number) == band]
    listed = autofixable_filtered(listed, readiness, autofixable)
    page = page_of([row.id for row in listed], limit, page_token)
    ids = [row.id for row in listed[page.start : page.end]]
    loaded = session.scalars(select(models.Issue).options(*ISSUE_LOAD_OPTIONS).where(models.Issue.id.in_(ids))).all() if ids else ()
    issues = in_key_order(ids, loaded, key=lambda issue: issue.id)
    views = issue_views(session, issues, zone, readiness, scores, with_estimates=selection.selects('status.estimate'))
    return with_page(shape.answer(views), request, response, page)


@router.post('', response_model=schemas.IssueWritten, status_code=status.HTTP_201_CREATED)
@serves_resource(IssueResourceWritten)
def create(issue: schemas.IssueCreate, session: DbSession, zone: RequestZone, caller: CurrentCaller, effects: Effects, shape: Shape):
    """File an issue. Under slate.pins.carry, a service's filing carries the pin of the person it files for."""
    if isinstance(caller, ScopedClient):
        refuse_a_scoped_filing(issue, caller.scopes)
    elif issue.pin_for is not None:
        raise ForbiddenException(Refusal.PERSON_PINS_THROUGH_THE_PIN_ROUTE, logger)
    db_issue = new_issue(session, issue, caller_actor(caller), effects)
    name_record(db_issue.number)
    session.commit()
    logger.info('issue_created', number=db_issue.number, repos=[member.repo for member in db_issue.footprint])
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, db_issue, zone)))


@router.get('/ready', status_code=status.HTTP_410_GONE, include_in_schema=False)
@answers_untagged(because='it answers 410 Gone, naming the route that replaced it')
def read_ready():
    """Registered ahead of `/{id}`, so a client from before `GET /queue` is told where the ready issues went."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail='GET /issues/ready is gone. GET /queue?step=build lists the ready issues, and `slate update` installs a CLI that reads it.',
    )


@router.get('/{id}', response_model=schemas.IssueDetail, status_code=status.HTTP_200_OK)
@serves_resource(IssueResource)
@selects_resource_fields(ISSUE)
@answers_untagged(because=SELDOM_UNCHANGED)
def read_one(
    id: str,
    issue: IssueFromPath,
    session: DbSession,
    zone: RequestZone,
    shape: Shape,
    selection: Fields,
    changes: ChangesQuery = None,
):
    """Under the resource media type, the issue whole, as `GET /records/{number}` answers it, or the fields that `fields` names."""
    if shape.asked:
        return shape.resource(
            record_resource(
                session, record_of(session, issue.number), zone, changes, selection.needs, asked_as=number_asked(session, id, issue.number)
            )
        )
    return fresh_issue_detail(session, issue, zone)


class Shortfall(NamedTuple):
    """Why one body refuses an update, and how near it came: its fields, then its status, then the issue's."""

    nearness: tuple[int, int]
    reason: str


class ScopedBody(NamedTuple):
    """A body a scope may send: only `fields` and each of `required`.

    Where each names any, it sets a status in `statuses` on an issue in `from_statuses`.
    """

    fields: frozenset[str]
    statuses: frozenset[str] = frozenset()
    from_statuses: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()

    def shortfall(self, issue: models.Issue | None, body: dict, writes: str) -> Shortfall | None:
        """The first thing this body refuses in the update or filing `writes` names, or None where it admits all of it.

        A filing has no issue yet, so `issue` is None and no body for it names `from_statuses`.
        """
        if extra := sorted(set(body) - self.fields):
            return Shortfall((0, -len(extra)), f'this {writes} also sets {", ".join(extra)}')
        if missing := sorted(self.required - set(body)):
            return Shortfall((0, -len(missing)), f'this {writes} names no {", ".join(missing)}')
        new_status = body.get('status')
        if self.statuses and new_status not in self.statuses:
            return Shortfall(
                (1, 0), f'this {writes} sets no status' if new_status is None else f'this {writes} sets the status {new_status}'
            )
        if self.from_statuses and issue is not None and issue.status not in self.from_statuses:
            return Shortfall((2, 0), f'#{issue.number} is {issue.status}')
        return None


def in_words(names: Sequence[str]) -> str:
    """The names as a sentence lists them: `a`, `a and b`, or `a, b and c`."""
    return names[0] if len(names) == 1 else f'{", ".join(names[:-1])} and {names[-1]}'


class ScopedBodies(NamedTuple):
    """The bodies one scope may send to a route whose handler narrows it, and the refusal it answers any other with.

    Where `names` holds the fields that the refusal lists, the refusal ends on them.
    """

    refusal: Refusal
    bodies: tuple[ScopedBody, ...]
    names: tuple[str, ...] = ()

    def refuses(self, issue: models.Issue | None, body: dict, writes: str) -> str | None:
        """Why this scope refuses the body, from the body it may send that came nearest, or None where one admits it."""
        shortfalls = []
        for admitted in self.bodies:
            if (shortfall := admitted.shortfall(issue, body, writes)) is None:
                return None
            shortfalls.append(shortfall)
        refusal = f'{self.refusal} {in_words(self.names)}' if self.names else str(self.refusal)
        return f'{refusal}; {max(shortfalls, key=lambda each: each.nearness).reason}'


CLOSING_STATUSES = frozenset(CLOSED_ISSUE_STATUSES)
UNCLOSED_STATUSES = frozenset(ISSUE_STATUSES) - CLOSING_STATUSES

# What a scoped client's update may carry, by each scope that reaches `ISSUE_UPDATE`.
# slate.issues.close completes an issue whose fix merged, slate.records.plan moves an issue between
# initiatives, tags it, places it in a pursuit or specifies it, and slate.records.recheck accepts, closes,
# renames or describes an issue a read against the world found wrong. A body passes when one body of one held
# scope admits all of it, so a client holding several still sends what each admits apart.
SCOPED_PLAN_FIELDS = ('initiative', 'acceptance', 'footprint', 'tags', 'pursuits', 'waits_on_event')
SCOPED_UPDATES: dict[str, ScopedBodies] = {
    ISSUES_CLOSE: ScopedBodies(
        Refusal.SCOPED_CLIENT_ONLY_CLOSES,
        (ScopedBody(frozenset({'status', 'closed_by'}), CLOSING_STATUSES, UNCLOSED_STATUSES),),
    ),
    RECORDS_PLAN: ScopedBodies(
        Refusal.SCOPED_CLIENT_ONLY_SETS_PLAN_FIELDS, (ScopedBody(frozenset(SCOPED_PLAN_FIELDS)),), names=SCOPED_PLAN_FIELDS
    ),
    RECORDS_RECHECK: ScopedBodies(
        Refusal.SCOPED_CLIENT_ONLY_RECHECKS,
        (
            ScopedBody(frozenset({'status'}), frozenset({'open'}), frozenset({'incoming'})),
            ScopedBody(frozenset({'status', 'closed_by', 'status_reason', 'duplicate_of'}), CLOSING_STATUSES, UNCLOSED_STATUSES),
            ScopedBody(frozenset({'title', 'description'})),
        ),
    ),
}


# What a scoped client's filing may carry, by each scope that reaches `ISSUE_CREATE`. Each files an
# incoming issue under no parent, so it waits for someone to accept it and holds back no parent.
# slate.records.plan files one with no pin. slate.pins.carry files one pinned for the person who
# chose it first, naming that person and the ref that carried their choice.
CARRIED_PIN_FIELDS = frozenset({'pin_for', 'pin_via'})
SCOPED_FILING_FIELDS = frozenset(schemas.IssueCreate.model_fields) - {'parent'}
FILED_INCOMING = frozenset({'incoming'})
SCOPED_FILINGS: dict[str, ScopedBodies] = {
    RECORDS_PLAN: ScopedBodies(
        Refusal.SCOPED_CLIENT_FILES_ONLY_AS_INCOMING, (ScopedBody(SCOPED_FILING_FIELDS - CARRIED_PIN_FIELDS, FILED_INCOMING),)
    ),
    PINS_CARRY: ScopedBodies(
        Refusal.SCOPED_CLIENT_FILES_ONLY_A_CARRIED_PIN,
        (ScopedBody(SCOPED_FILING_FIELDS, FILED_INCOMING, required=CARRIED_PIN_FIELDS),),
    ),
}


def refuse_unless_one_held_scope_admits(
    narrowings: dict[str, ScopedBodies], issue: models.Issue | None, body: dict, scopes: frozenset[str], writes: str, fits_none: Refusal
) -> None:
    """Pass a body one held scope admits whole. Otherwise refuse it, naming why each held scope does."""
    reasons = []
    for scope, narrowing in narrowings.items():
        if scope in scopes:
            if (reason := narrowing.refuses(issue, body, writes)) is None:
                return
            reasons.append((scope, reason))
    if len(reasons) == 1:
        raise ForbiddenException(reasons[0][1], logger)
    each = ' '.join(f'{scope}: {reason}.' for scope, reason in reasons)
    raise ForbiddenException(f'{fits_none}. {each}', logger)


def refuse_a_scoped_update(issue: models.Issue, update_data: dict, scopes: frozenset[str]) -> None:
    refuse_unless_one_held_scope_admits(SCOPED_UPDATES, issue, update_data, scopes, 'update', Refusal.SCOPED_UPDATE_FITS_NO_HELD_SCOPE)


def refuse_a_scoped_filing(issue: schemas.IssueCreate, scopes: frozenset[str]) -> None:
    """Each field the filing sends, its status included, is what a held scope must admit, so a null field counts as unsent."""
    filing = issue.model_dump(exclude_none=True)
    refuse_unless_one_held_scope_admits(SCOPED_FILINGS, None, filing, scopes, 'filing', Refusal.SCOPED_FILING_FITS_NO_HELD_SCOPE)


@router.patch('/{id}', response_model=schemas.IssueWritten, status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceWritten)
@selects_resource_fields(ISSUE)
def update(
    issue: IssueFromPath,
    update: schemas.IssueUpdate,
    session: DbSession,
    zone: RequestZone,
    caller: CurrentCaller,
    effects: Effects,
    shape: Shape,
    selection: Fields,
):
    """Change the fields the body names. Under the resource media type, `fields` cuts the answer and composes only what it names."""
    update_data = update.model_dump(exclude_unset=True)
    logger.debug('issue_update', number=issue.number, fields=sorted(update_data))
    now = dt.datetime.now(dt.UTC)
    if isinstance(caller, ScopedClient):
        refuse_a_scoped_update(issue, update_data, caller.scopes)
        signed_in = caller.client_id
    else:
        signed_in = caller.actor

    if (issue_type := update_data.get('type')) is not None:
        validate_lookup(session, models.IssueType, issue_type, 'issue type')
    joined: models.Initiative | None = None
    adopted_by: models.Issue | None = None
    if 'initiative' in update_data:
        ref = update_data.pop('initiative')
        if ref is None:
            issue.initiative_id = None
        else:
            initiative = resolve_initiative(session, ref)
            if initiative.id != issue.initiative_id:
                ensure_initiative_open(initiative)
                joined = initiative
            issue.initiative_id = initiative.id
    if (pursuits := update_data.pop('pursuits', None)) and issue.initiative_id is not None:
        raise unprocessable(IN_AN_INITIATIVE_TAKES_ITS_PURSUITS)
    if joined is not None:
        drop_issue_pursuits(session, issue.number, effects)
    elif pursuits is not None:
        set_record_pursuits(session, issue.number, resolve_pursuits(session, pursuits), effects)
    if 'parent' in update_data:
        ref = update_data.pop('parent')
        # The relationship, not the column, so a reopen in this same update walks
        # up from the new parent rather than the one still loaded.
        if ref is None:
            issue.parent = None
        else:
            parent = resolve_issue(session, ref)
            if parent.id != issue.parent_id:
                if update_data.get('status', issue.status) not in CLOSED_ISSUE_STATUSES:
                    ensure_parent_open(parent)
                adopted_by = parent
            issue.parent = parent
    if 'discovered_from' in update_data:
        ref = update_data.pop('discovered_from')
        issue.discovered_from_id = None if ref is None else resolve_issue(session, ref).id
    if 'labels' in update_data:
        set_labels(session, issue, update_data.pop('labels'))
    if 'tags' in update_data:
        set_record_tags(session, issue.number, resolve_tags(session, update_data.pop('tags')))
    footprint = footprint_edit(update, update_data)

    change = apply_status_transition(session, issue, update_data, now, effects, signed_in=signed_in)
    refuse_loop_on_change(session, issue, joined, adopted_by, change.reopened)

    for attr, value in update_data.items():
        setattr(issue, attr, value)
    issue.updated_ts = now
    if footprint is not None:
        apply_footprint_edit(session, issue, footprint, now, effects)
        warn_open_issues_sharing_paths(session, issue, effects)
    # After the row is whole, because reading the claim flushes it, and a later change would reach
    # the audit trail as a second write.
    if change.closing:
        end_with_record(session, issue.number, issue.status, now, issue.closed_by, effects)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone, needed=selection.needs)))


@router.delete('/{id}', response_model=schemas.RecordDeleted, status_code=status.HTTP_200_OK)
def delete(issue: IssueFromPath, session: DbSession, caller: CurrentCaller, effects: Effects):
    """Delete the issue's record, which takes the issue, its edges, claims, worklogs, documents, artifacts and comments with it.

    The answer names what it took and each issue that lost its link to this one.
    """
    deleted = record_summaries(session, [issue.number])[issue.number]
    name_issue_delete(session, issue, caller_actor(caller), dt.datetime.now(dt.UTC), effects)
    delete_record(session, issue.number)
    session.commit()
    logger.info('issue_deleted', number=deleted.number)
    return effects.answer(schemas.RecordDeleted, deleted=deleted)


@router.get('/{id}/steps', response_model=schemas.IssueSteps, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.IssueSteps))
@versioned(reads={'span_hour_amounts'})
def read_steps(issue: IssueFromPath, session: DbSession, settings: Annotated[Settings, Depends(get_settings)], selection: Fields):
    """This issue's planning depth, read from its documents, and what like issues cost at each depth, beside the rule that decides."""
    return selection.answer(issue_steps(session, issue, settings.steps.rule))


@router.post('/{id}/rank', response_model=schemas.IssueWritten, status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceWritten)
def rank(issue: IssueFromPath, move: schemas.RecordRankMove, session: DbSession, zone: RequestZone, effects: Effects, shape: Shape):
    """Place this issue directly before or after another issue in the queue.

    Inside an initiative it moves among that initiative's issues. One standing
    alone is a slot, which its placed score places, so its move is refused. A
    move that would land anywhere but beside the record named is refused, naming why.
    """
    move_in_queue(session, zone, issue.record, move)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone)))


@router.post('/{id}/pin', response_model=schemas.IssueWritten, status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceWritten)
def pin(
    issue: IssueFromPath,
    request: schemas.RecordPin,
    session: DbSession,
    caller: CurrentCaller,
    zone: RequestZone,
    effects: Effects,
    shape: Shape,
):
    """Hold this issue ahead of every score in the queue, a person's choice alone, until unpinned or closed."""
    if issue.is_closed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f'#{issue.number} is {issue.status}, so the queue has no place to pin.'
        )
    if issue.initiative is not None and issue.initiative.status == 'someday':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'#{issue.number} is shelved in the someday initiative #{issue.initiative.number}, so no pin would show.',
        )
    pin_record(session, issue.record, request, caller_actor(caller), effects)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone)))


@router.delete('/{id}/pin', response_model=schemas.IssueWritten, status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceWritten)
def unpin(issue: IssueFromPath, session: DbSession, zone: RequestZone, effects: Effects, shape: Shape):
    """Return this issue to the place its initiative or its placed score gives it."""
    unpin_record(issue.record, effects)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone)))


@router.post('/{id}/refs', response_model=schemas.IssueWritten, status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceWritten)
def link(
    issue: IssueFromPath,
    request: schemas.RecordRefsLink,
    session: DbSession,
    caller: CurrentCaller,
    zone: RequestZone,
    effects: Effects,
    shape: Shape,
):
    """Link each ref. A ref already linked keeps its note and linker, and the answer warns."""
    linker = signer_named_or_caller(caller, request.linked_by, Refusal.SCOPED_CLIENT_LINKS_REFS_AS_ITSELF)
    link_refs(session, issue.number, request.refs, request.note, linker, effects)
    issue.updated_ts = dt.datetime.now(dt.UTC)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone)))


@router.post('/{id}/dependencies', response_model=schemas.IssueWritten, status_code=status.HTTP_201_CREATED)
@serves_resource(IssueResourceWritten)
def add_dependency(
    issue: IssueFromPath, dependency: schemas.RecordDependencyCreate, session: DbSession, zone: RequestZone, effects: Effects, shape: Shape
):
    """`POST /records/{ref}/dependencies` writes the same edge from the same body, and also takes an initiative."""
    add_issue_dependency(session, issue, dependency.depends_on, dependency.holds)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone)))


@router.delete('/{id}/dependencies/{dep_id}', response_model=schemas.IssueWritten, status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceWritten)
def remove_dependency(issue: IssueFromPath, dep_id: str, session: DbSession, zone: RequestZone, effects: Effects, shape: Shape):
    """Answer the issue the edge is gone from, so its remaining dependencies and readiness are read with it."""
    remove_issue_dependency(session, issue, dep_id)
    session.commit()
    return shape.answer(effects.answer(schemas.IssueWritten, issue=fresh_issue_detail(session, issue, zone)))
