"""Every kind of open work in the order to take it, and the held work apart from it. `GET /queue` answers it.

Each row carries the step taking it means:

- `discuss` for an idea nobody has promoted
- `shape`, `design` or `preflight` for an active initiative, the first of them it plans past its furthest
  checked step, whether or not it holds open issues
- `decide` for a ready decision issue
- `build` for any other ready issue, and for a held initiative whose issues are being built or that has
  no step left to offer
- `retro` for an active initiative that plans one, past its steps before building with no unclosed issue

An initiative's step reads its stage from `services/record_steps.py` and skips each step it marks as
not planned, so a step it will not run is never offered. An initiative at `build` is not a row of
its own, because its issues are, and neither is one with no step left to offer unless it is held.
One offered `design` or `preflight` is a row beside its open issues, so a step never holds work back. A someday
initiative is set aside, so neither it nor its shelved issues are rows. The order is the slots
`services/issue_readiness.py` derives, so an initiative's work runs together, and the order reads each slot's placed score.

A live claim says someone is working the record, so a held record is listed under its holder rather
than at its place in the queue. Held rows are whatever the record is, ready or not.

A live claim on an initiative says someone is running its plan, so each ready issue in that plan to
build is listed under that holder too, naming the initiative as `held_through`. A decision stays
queued, because it waits on a person whoever coordinates. Readiness ignores the initiative's claim,
so a worker's own claim and every other reader of readiness see the issue as ready. A read of one
plan keeps that plan queued under its own initiative's claim. It keeps each unclaimed issue of that
initiative queued too, though a waiting initiative's earlier claim holds it for every other reader,
and names each such claimed plan on the row. It still lists an issue of another initiative that
another held plan keeps under that holder, so two coordinators never both take it.

`queued_issues`, `open_initiative_rows`, `initiative_row_step` and `open_ideas` say which records
are rows. `issue_spot` and `record_spot` say where each sits and what put it there, and
`QueuePlacement` places it, so every queue read lists the same rows in the same order.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import NamedTuple
from typing import TypedDict

from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.interfaces import ORMOption

from slate import models
from slate import schemas
from slate.models.record import Kind
from slate.models.worklog import BUILD
from slate.models.worklog import STEPS_AFTER_BUILD
from slate.models.worklog import STEPS_BEFORE_BUILD
from slate.models.worklog import WORKLOG_STEPS
from slate.schemas.queue import DECIDE
from slate.schemas.queue import DISCUSS
from slate.schemas.queue import IdeaRow
from slate.schemas.queue import InitiativeRow
from slate.schemas.queue import IssueRow
from slate.schemas.queue import PlacedBy
from slate.schemas.queue import QueueRowBase
from slate.schemas.queue import Step
from slate.schemas.ready_filter import ReadyFilter
from slate.schemas.ready_filter import RecordGroupings
from slate.schemas.record_scores import Band
from slate.services.claim_views import live_claims_on_every_record
from slate.services.held_plans import held_plans
from slate.services.held_plans import holding_claim
from slate.services.held_plans import issue_step
from slate.services.held_plans import issues_at_step
from slate.services.held_plans import plan_claims
from slate.services.idea_views import idea_views
from slate.services.initiative_views import IssueCounts
from slate.services.initiative_views import initiative_views
from slate.services.initiative_views import issue_count_columns
from slate.services.issue_filters import apply_label_filter
from slate.services.issue_filters import apply_repo_filter
from slate.services.issue_filters import autofixable_filtered
from slate.services.issue_readiness import PINNED
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import QueueKey
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_readiness import slot_placed_by
from slate.services.issue_views import ISSUE_LOAD_OPTIONS
from slate.services.issue_views import calendar_now
from slate.services.issue_views import issue_views
from slate.services.open_records import is_open
from slate.services.plan_overlaps import PlanOverlap
from slate.services.plan_overlaps import held_work
from slate.services.plan_overlaps import initiative_titles
from slate.services.plan_overlaps import open_issues_naming_paths
from slate.services.plan_overlaps import overlaps_with_held
from slate.services.plan_overlaps import plans_of
from slate.services.plan_overlaps import shared_paths
from slate.services.plan_rounds import plan_rounds
from slate.services.record_groupings import narrowed_to_groupings
from slate.services.record_lookup import resolve_initiative
from slate.services.record_scores import Scores
from slate.services.record_scores import score_all
from slate.services.record_work import RecordWork
from slate.services.record_work import record_work
from slate.services.row_pages import Page
from slate.services.row_pages import page_of
from slate.services.vocabulary import validate_lookup

type Row = IssueRow | InitiativeRow | IdeaRow


def initiative_step(stage: str, not_planned_steps: Collection[str], open_count: int) -> Step | None:
    """The first planned step past `stage` before building, else `build` while its issues are the work, else the first planned one after.

    Each step offered lies past `stage`. None is no step to offer: once its issues close, no planned
    step is left past `stage`.
    """
    passed = 0 if stage == 'idea' else WORKLOG_STEPS.index(stage) + 1
    for step in STEPS_BEFORE_BUILD[passed:]:
        if step not in not_planned_steps:
            return step
    if open_count:
        return BUILD
    after_stage = (step for step in STEPS_AFTER_BUILD if WORKLOG_STEPS.index(step) >= passed)
    return next((step for step in after_stage if step not in not_planned_steps), None)


def initiative_row_step(
    number: int, steps: schemas.InitiativeSteps, open_count: int, readiness: IssueReadiness, held: Collection[int]
) -> Step | None:
    """The step an open initiative lists at, or None where it is no row of its own.

    It lists alone at a step other than `build` where the queue holds its slot, and under its holder
    whenever held. One with no step left is still its holder's while held, so it lists at the build
    its issues carry.
    """
    offered = initiative_step(steps.stage, steps.not_planned_steps, open_count)
    step = BUILD if offered is None else offered
    queued_alone = step != BUILD and number in readiness.slot_key_by_number
    return step if queued_alone or number in held else None


class QueueRowFields(TypedDict):
    step: Step
    score: float | None
    band: Band
    score_inherited_from: int | None
    pinned: bool
    placed_by: PlacedBy
    raised_by: int | None


class QueueSpot(NamedTuple):
    """Where a record sits in the queue, the step taking it means, what put it there, and the band of its score now."""

    key: QueueKey
    step: Step
    placed_by: PlacedBy
    band: Band
    score_inherited_from: int | None
    raised_by: int | None = None

    def row_fields(self) -> QueueRowFields:
        """What every queue read's row carries from its spot."""
        return QueueRowFields(
            step=self.step,
            score=self.key.score,
            band=self.band,
            score_inherited_from=self.score_inherited_from,
            pinned=self.key.pin == PINNED,
            placed_by=self.placed_by,
            raised_by=self.raised_by,
        )


def scored_as(scores: Scores, number: int) -> tuple[Band, int | None]:
    """The band of a record's effective score, and the record it took that score from, where not its own."""
    scoring = scores.of(number)
    return ('unscored', None) if scoring is None else (scoring.effective_band, scoring.inherited_from)


def issue_spot(readiness: IssueReadiness, issue: models.Issue, scores: Scores) -> QueueSpot:
    """An issue sits where readiness placed it, else alone at its own placed score."""
    band, inherited_from = scored_as(scores, issue.number)
    return QueueSpot(
        key=readiness.sort_key(issue),
        step=issue_step(issue.type),
        placed_by=readiness.issue_placed_by(issue),
        band=band,
        score_inherited_from=inherited_from,
        raised_by=readiness.raised_by.get(issue.id),
    )


def record_spot(readiness: IssueReadiness, number: int, placed_score: float | None, step: Step, scores: Scores) -> QueueSpot:
    """An initiative or an idea sits at its own placed score, in the slot readiness holds for it."""
    key = readiness.record_sort_key(number, placed_score)
    return QueueSpot(key, step, slot_placed_by(key), *scored_as(scores, number))


def idea_spot(readiness: IssueReadiness, idea: models.Idea, scores: Scores) -> QueueSpot:
    return record_spot(readiness, idea.number, idea.placed_score, DISCUSS, scores)


@dataclass
class QueuePlacement[PlacedRow: QueueRowBase]:
    """The one placement step of every queue read: a row goes under the claim holding it, else into the queue at its spot."""

    held: Mapping[int, models.Claim]
    plans: Mapping[int, models.Claim]
    queued: list[tuple[QueueKey, PlacedRow]] = field(default_factory=list)
    claimed: list[tuple[str, QueueKey, PlacedRow]] = field(default_factory=list)

    def place(self, spot: QueueSpot, row: PlacedRow) -> models.Claim | None:
        """Place `row` at `spot`, and answer the claim holding it, or None where it is queued."""
        claim = holding_claim(row.number, row.step, self.held, self.plans)
        if claim is None:
            self.queued.append((spot.key, row))
            return None
        if claim.record_number != row.number:
            row.held_through = claim.record_number
        row.holder = claim.holder
        self.claimed.append((claim.holder, spot.key, row))
        return claim

    def queue_rows(self) -> list[PlacedRow]:
        """The unheld rows, first row next."""
        return [row for _, row in sorted(self.queued, key=lambda pair: pair[0])]

    def claimed_rows(self) -> list[PlacedRow]:
        """The held rows, by holder, then in queue order."""
        return [row for _, _, row in sorted(self.claimed, key=lambda entry: (entry[0], entry[1]))]


def path_overlaps(overlaps: Iterable[PlanOverlap]) -> list[schemas.PathOverlap]:
    return [
        schemas.PathOverlap(
            number=overlap.number,
            kind=overlap.kind,
            title=overlap.title,
            holder=overlap.holder,
            expires_ts=overlap.expires_ts,
            paths=overlap.paths,
        )
        for overlap in overlaps
    ]


def name_overlaps(session: Session, placement: QueuePlacement[Row], held: Mapping[int, models.Claim]) -> None:
    """Fill each row's `overlaps` and `ready_overlaps`, as `schemas.QueueRowBase` says each kind of row reads them."""
    issues = open_issues_naming_paths(session)
    by_number = {issue.number: issue for issue in issues}
    plans = plans_of(issues)
    work = held_work(session, held, issues)
    titles = initiative_titles(session, work.plans)
    queued_issues = [by_number[row.number] for _, row in placement.queued if isinstance(row, IssueRow) and row.number in by_number]
    queued = {row.number for _, row in placement.queued}
    for row in [*(row for _, row in placement.queued), *(row for _, _, row in placement.claimed)]:
        if isinstance(row, InitiativeRow):
            row.overlaps = path_overlaps(overlaps_with_held(plans.get(row.number, []), {row.number}, work, titles))
            continue
        if not isinstance(row, IssueRow) or (issue := by_number.get(row.number)) is None:
            continue
        row.overlaps = path_overlaps(
            overlaps_with_held([issue], {issue.initiative} if issue.initiative is not None else set(), work, titles)
        )
        if issue.initiative is None and row.number in queued:
            row.ready_overlaps = [
                schemas.ReadyOverlap(number=other.number, title=other.title, paths=paths)
                for other in queued_issues
                if other.number != issue.number and (paths := shared_paths([issue], [other]))
            ]


# A queue filter narrows ideas and initiatives too when it is a grouping, or the initiative whose own row
# and issues it keeps. Every other filter reads only issues, so one added to `ReadyFilter` leaves them out.
ISSUE_ONLY_FILTERS = frozenset(ReadyFilter.model_fields) - frozenset(RecordGroupings.model_fields) - {'initiative'}


def reads_only_issues(filters: schemas.QueueFilter) -> bool:
    return any(getattr(filters, name) is not None for name in ISSUE_ONLY_FILTERS)


def wanted(filters: schemas.QueueFilter, step: Step) -> bool:
    return filters.step is None or filters.step == step


def queued_issues(
    session: Session,
    readiness: IssueReadiness,
    filters: ReadyFilter,
    step: Step | None,
    held: Collection[int] = (),
    within: Collection[int] | None = None,
    options: Sequence[ORMOption] = ISSUE_LOAD_OPTIONS,
) -> list[models.Issue]:
    """The ready issues at `step`, and the unclosed ones `held` names, narrowed by `filters`, in queue order.

    `within` replaces the first two with these numbers, ready or not. `options` say what each issue loads.
    """
    query = select(models.Issue).options(*options)
    if within is not None:
        query = query.where(models.Issue.number.in_(list(within)) & is_open(Kind.ISSUE))
    else:
        query = query.where(or_(models.Issue.id.in_(readiness.ready), models.Issue.number.in_(list(held)) & is_open(Kind.ISSUE)))
    if filters.type is not None:
        validate_lookup(session, models.IssueType, filters.type, 'issue type')
        query = query.where(models.Issue.type == filters.type)
    if filters.free is not None:
        query = query.where(models.Issue.initiative_id.is_(None) if filters.free else models.Issue.initiative_id.is_not(None))
    if (at_step := issues_at_step(step)) is not None:
        query = query.where(at_step)
    if filters.initiative is not None:
        query = query.where(models.Issue.initiative_id == resolve_initiative(session, filters.initiative).id)
    query = apply_label_filter(apply_repo_filter(query, filters.repo), filters.label, session)
    query = narrowed_to_groupings(query, Kind.ISSUE, filters, session)
    issues = sorted(session.scalars(query).all(), key=readiness.sort_key)
    return autofixable_filtered(issues, readiness, filters.autofixable)


@dataclass(frozen=True)
class HoldCandidates:
    """`passed_over` holds each ready issue another holder's plan keeps from `issues`, with that holder's claim."""

    issues: list[models.Issue]
    passed_over: dict[int, models.Claim]


def candidates_to_hold(session: Session, readiness: IssueReadiness, filters: ReadyFilter, holder: str, now: dt.datetime) -> HoldCandidates:
    """The issues `POST /claims/next` may hold, in queue order: step `build`, less the plan of an initiative another holder claims."""
    plans = held_plans(session, live_claims_on_every_record(session, now))
    ready = queued_issues(session, readiness, filters, 'build')
    passed_over = {issue.number: plans[issue.number] for issue in ready if issue.number in plans and plans[issue.number].holder != holder}
    return HoldCandidates(issues=[issue for issue in ready if issue.number not in passed_over], passed_over=passed_over)


@dataclass(frozen=True)
class ReaderPlans:
    """What the claimed plans keep from one queue read.

    `holding` is the claim that lists each issue under its holder. `also_in` names, for an issue the read queues,
    each other claimed initiative whose plan holds it too.
    """

    holding: dict[int, models.Claim]
    also_in: dict[int, list[int]] = field(default_factory=dict)


def plans_for_reader(plans: Mapping[int, Sequence[models.Claim]], work: RecordWork | None, own: Collection[int]) -> ReaderPlans:
    """The claim keeping each issue of a claimed plan from this read, from `plan_claims`'s claims, earliest first.

    `work` is the plan `for_record` reads, and `own` the issues of its initiative. Its coordinator reads that plan
    whole, so neither its own claim nor a waiting initiative's moves an issue in `own`. An issue of another initiative
    that another plan's earlier claim keeps still lists under that holder, so two coordinators never both take it.
    """
    if work is None:
        return ReaderPlans({number: claims[0] for number, claims in plans.items()})
    holding: dict[int, models.Claim] = {}
    also_in: dict[int, list[int]] = {}
    for number, claims in plans.items():
        if number not in own and claims[0].record_number != work.number:
            holding[number] = claims[0]
        elif others := [claim.record_number for claim in claims if claim.record_number != work.number]:
            also_in[number] = others
    return ReaderPlans(holding, also_in)


def own_issues(issues: Iterable[models.Issue], work: RecordWork | None) -> set[int]:
    """Each of `issues` whose initiative is the one `work` reads."""
    if work is None or work.kind != Kind.INITIATIVE:
        return set()
    return {issue.number for issue in issues if issue.initiative is not None and issue.initiative.number == work.number}


def read_queue(
    session: Session, zone: str, filters: schemas.QueueFilter, limit: int | None, page_token: str | None
) -> tuple[schemas.Queue, Page]:
    now = calendar_now(zone)[1]
    return queue_page_as_measured(session, zone, now, measure_readiness(session, now, zone), filters, limit, page_token=page_token)


def queue_as_measured(
    session: Session,
    zone: str,
    now: dt.datetime,
    readiness: IssueReadiness,
    filters: schemas.QueueFilter,
    limit: int | None,
    plans_hold: bool = True,
    scores: Scores | None = None,
) -> schemas.Queue:
    """The queue's first `limit` rows from readiness already measured at `now`, as `queue_page_as_measured` reads them."""
    return queue_page_as_measured(session, zone, now, readiness, filters, limit, plans_hold, scores)[0]


def queue_page_as_measured(
    session: Session,
    zone: str,
    now: dt.datetime,
    readiness: IssueReadiness,
    filters: schemas.QueueFilter,
    limit: int | None,
    plans_hold: bool = True,
    scores: Scores | None = None,
    page_token: str | None = None,
) -> tuple[schemas.Queue, Page]:
    """The queue from readiness already measured at `now`, so a read that needs readiness for more shares its pass and its order.

    `plans_hold` lists a held initiative's plan under its holder. `for_record` reads one plan whole, as `plans_for_reader`
    says, so neither its own claim nor a waiting one moves its initiative's issues.
    A read that scored already passes its `scores`, so the tracker is scored once. The page cuts `queue`, and `claimed`
    comes whole. An issue row's record is built only once its row is on the page or claimed.
    """
    held = live_claims_on_every_record(session, now)
    work = record_work(session, filters.for_record) if filters.for_record is not None else None
    reads_issues = filters.step in (None, DECIDE, BUILD)
    issues = queued_issues(session, readiness, filters, filters.step, held, None if work is None else work.unblocks) if reads_issues else []
    plans = plans_for_reader(plan_claims(session, held), work, own_issues(issues, work)) if plans_hold else ReaderPlans({})
    placement: QueuePlacement[Row] = QueuePlacement(held, plans.holding)
    scores = scores if scores is not None else score_all(session, now, zone)

    reads_other_kinds = not reads_only_issues(filters)
    initiative = resolve_initiative(session, filters.initiative) if filters.initiative is not None else None
    if work is not None:
        reads_other_kinds = reads_other_kinds and work.kind != Kind.ISSUE
        if work.kind == Kind.INITIATIVE and initiative is None:
            initiative = resolve_initiative(session, work.number)

    unviewed: dict[int, models.Issue] = {}
    if reads_issues:
        merge_held_by = {
            number: readiness.merge_held_by.get(issue_id, ()) for number, issue_id in readiness.unclosed_issue_by_number.items()
        }
        rounds = plan_rounds(work.unblocks, merge_held_by) if work is not None else {}
        for issue in issues:
            spot = issue_spot(readiness, issue, scores)
            issue_row = IssueRow.model_construct(
                **spot.row_fields(),
                number=issue.number,
                title=issue.title,
                unblocks=[] if work is None else work.unblocks.get(issue.number, []),
                round=rounds.get(issue.number),
            )
            unviewed[issue.number] = issue
            if placement.place(spot, issue_row) is None:
                issue_row.also_in_claimed_plans = plans.also_in.get(issue.number, [])

    if reads_other_kinds and filters.step not in (DISCUSS, DECIDE) and (work is None or work.kind == Kind.INITIATIVE):
        for initiative_view in open_initiatives(session, initiative, filters, scores):
            step = initiative_row_step(initiative_view.number, initiative_view, initiative_view.open_count, readiness, held)
            if step is None or not wanted(filters, step):
                continue
            spot = record_spot(readiness, initiative_view.number, initiative_view.placed_score, step, scores)
            initiative_row = InitiativeRow(
                **spot.row_fields(), number=initiative_view.number, title=initiative_view.name, record=initiative_view
            )
            placement.place(spot, initiative_row)

    if reads_other_kinds and initiative is None and wanted(filters, DISCUSS):
        ideas = open_ideas(session, filters, None if work is None else work.number)
        for idea, idea_view in zip(ideas, idea_views(session, ideas, scores), strict=True):
            spot = idea_spot(readiness, idea, scores)
            placement.place(spot, IdeaRow(**spot.row_fields(), number=idea_view.number, title=idea_view.title, record=idea_view))

    name_overlaps(session, placement, held)
    queue = placement.queue_rows()
    page = page_of([row.number for row in queue], limit, page_token)
    shown, claimed = queue[page.start : page.end], placement.claimed_rows()
    viewed = [row for row in [*shown, *claimed] if isinstance(row, IssueRow) and row.number in unviewed]
    for row, view in zip(viewed, issue_views(session, [unviewed[row.number] for row in viewed], zone, readiness, scores), strict=True):
        row.record = view
    return schemas.Queue(queue=shown, claimed=claimed), page


def open_initiative_rows(
    session: Session, only: models.Initiative | None, groupings: RecordGroupings, *options: ORMOption
) -> list[tuple[models.Initiative, IssueCounts]]:
    """Active initiatives, and someday ones too since a claim may hold one, each with its issues counted.

    `only` narrows to one, and `groupings` to those in each grouping it names. `options` say what each initiative loads.
    """
    query: Any = (
        select(models.Initiative, *issue_count_columns())
        .options(*options)
        .outerjoin(models.Issue, models.Issue.initiative_id == models.Initiative.id)
        .where(is_open(Kind.INITIATIVE))
        .group_by(models.Initiative.id)
    )
    if only is not None:
        query = query.where(models.Initiative.id == only.id)
    query = narrowed_to_groupings(query, Kind.INITIATIVE, groupings, session)
    return [(row[0], IssueCounts.of(row)) for row in session.execute(query).all()]


def open_initiatives(
    session: Session, only: models.Initiative | None, groupings: RecordGroupings, scores: Scores
) -> list[schemas.Initiative]:
    return initiative_views(session, open_initiative_rows(session, only, groupings), scores)


def open_ideas(session: Session, groupings: RecordGroupings, only: int | None = None, *options: ORMOption) -> Sequence[models.Idea]:
    """Every open idea, each a queue row at `discuss`. `groupings` and `only` narrow them, and `options` say what each loads."""
    query = narrowed_to_groupings(select(models.Idea).options(*options).where(is_open(Kind.IDEA)), Kind.IDEA, groupings, session)
    if only is not None:
        query = query.where(models.Idea.number == only)
    return session.scalars(query).all()
