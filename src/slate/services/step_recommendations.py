"""What each planning step's review gave on initiatives like this one, printed beside the rule that decides.

A review's points are accepted, changed or rejected, as `step_outcomes` records them. Accepted plus
changed is what the user kept. An initiative's size is its issues, less those canceled, and the
repos they name. A step's history is its `NEAREST` outcomes on the other initiatives nearest in size.

The read gives counts and no verdict. A step's cost is its whole session, and the review is one part
of that. So a rate of catch over that cost says nothing about whether the review is worth running.

Under `TOO_LITTLE_HISTORY` outcomes like it, the read says so. When no review recorded a step while
others have outcomes, the step reads that no catch is recorded. The rule decides in every case.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Text
from sqlalchemy import any_
from sqlalchemy import bindparam
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.estimate import TOO_LITTLE_HISTORY
from slate.models.worklog import REVIEWED_STEPS
from slate.models.worklog import ReviewedStep
from slate.schemas.step_recommendations import PlanningDepth
from slate.services.cost_amounts import AMOUNT_SUM
from slate.services.cost_amounts import ITS_AMOUNTS
from slate.services.cost_amounts import weighted_cost
from slate.services.estimates import likenesses
from slate.services.estimates import read_history
from slate.services.estimates import reference_class
from slate.services.footprint import repos_of_grouped_issues
from slate.services.steps_not_planned import steps_not_planned
from slate.services.weights import weights_in_force

# The outcomes of one step, nearest in size, that its history counts.
NEAREST = 20
# Each document kind that marks an issue's depth, deepest first.
DEPTH_BY_DOCUMENT: tuple[tuple[str, PlanningDepth], ...] = (('design', 'design'), ('plan', 'plan'))


@dataclass(frozen=True)
class Size:
    issues: int
    repos: int


def size_distance(target: Size, other: Size) -> float:
    return abs(math.log2((target.issues + 1) / (other.issues + 1))) + abs(math.log2((target.repos + 1) / (other.repos + 1)))


def initiative_sizes(session: Session, numbers: Collection[int]) -> dict[int, Size]:
    """Each initiative's issues, less those canceled, and the repos their footprints reach, by its number."""
    kept = models.Issue.status != 'canceled'
    rows = session.execute(
        select(
            models.Initiative.number,
            func.count(models.Issue.id).filter(kept).label('issues'),
            func.coalesce(func.cardinality(repos_of_grouped_issues(kept)), 0).label('repos'),
        )
        .outerjoin(models.Issue, models.Issue.initiative_id == models.Initiative.id)
        .where(models.Initiative.number.in_(list(numbers)))
        .group_by(models.Initiative.number)
    )
    return {row.number: Size(row.issues, row.repos) for row in rows}


def step_costs(session: Session, numbers: Collection[int], kinds: Mapping[str, float]) -> dict[tuple[int, str], float]:
    """What each record's worklogs at each step spent, weighed, by number and step. A step that reported nothing is left out."""
    if not numbers or not kinds:
        return {}
    declared = bindparam('declared_kinds', sorted(kinds), type_=ARRAY(Text))
    rows = session.execute(
        select(models.Worklog.record_number, models.Worklog.step, models.CostAmount.kind, AMOUNT_SUM)
        .join(models.WorklogSpan, models.WorklogSpan.worklog_id == models.Worklog.id)
        .join(models.CostMoment, models.CostMoment.span_id == models.WorklogSpan.id)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(
            models.Worklog.record_number.in_(list(numbers)),
            models.Worklog.step.is_not(None),
            models.CostAmount.kind == any_(declared),
        )
        .group_by(models.Worklog.record_number, models.Worklog.step, models.CostAmount.kind)
    )
    amounts: dict[tuple[int, str], dict[str, float]] = defaultdict(dict)
    for row in rows:
        amounts[(row.record_number, row.step)][row.kind] = float(row.amount)
    return {key: weighted_cost(spent, kinds) for key, spent in amounts.items()}


def outcome_view(outcome: models.StepOutcome) -> schemas.StepOutcome:
    return schemas.StepOutcome(
        initiative_number=outcome.initiative_number,
        step=cast(ReviewedStep, outcome.step),
        accepted=outcome.accepted,
        changed=outcome.changed,
        rejected=outcome.rejected,
        caught=outcome.caught,
        recorded_ts=outcome.recorded_ts,
        recorded_by=outcome.recorded_by,
    )


@dataclass(frozen=True)
class Observed:
    initiative: int
    caught: int
    rejected: int
    cost: float
    size: Size


def step_history(like: list[Observed]) -> schemas.StepHistory:
    return schemas.StepHistory(
        outcomes=len(like),
        like_numbers=[seen.initiative for seen in like],
        caught=sum(seen.caught for seen in like),
        rejected=sum(seen.rejected for seen in like),
        cost=sum(seen.cost for seen in like),
    )


def history_note(step: ReviewedStep, history: schemas.StepHistory, recorded: Collection[str]) -> str:
    """What the outcomes like it say of one step's review.

    A step that no outcome names, while others have some, records no catch, as a step with no
    review does. Before any outcome exists, every step reads as too little history.
    """
    if recorded and step not in recorded:
        return 'no catch recorded: the rule decides'
    if history.outcomes < TOO_LITTLE_HISTORY:
        outcomes = 'outcome' if history.outcomes == 1 else 'outcomes'
        return f'too little history: {history.outcomes} {step} {outcomes} like it, so the rule decides'
    return (
        f'on {history.outcomes} initiatives like it, its review gave {history.caught / history.outcomes:.0f} points each '
        f'that were kept, and {history.rejected} of {history.caught + history.rejected} were rejected; the rule decides'
    )


def recorded_outcomes(session: Session) -> Sequence[models.StepOutcome]:
    return session.scalars(select(models.StepOutcome)).all()


def initiative_step_recommendations(
    session: Session, initiative: models.Initiative, rule: str | None
) -> schemas.InitiativeStepRecommendations:
    weights = weights_in_force(session)
    outcomes = recorded_outcomes(session)
    numbers = {outcome.initiative_number for outcome in outcomes} | {initiative.number}
    sizes = initiative_sizes(session, numbers)
    costs = step_costs(session, numbers, weights.kinds)
    observed: dict[str, list[Observed]] = defaultdict(list)
    own: dict[str, models.StepOutcome] = {}
    for outcome in outcomes:
        if outcome.initiative_number == initiative.number:
            own[outcome.step] = outcome
            continue
        number = outcome.initiative_number
        cost = costs.get((number, outcome.step), 0.0)
        observed[outcome.step].append(Observed(number, outcome.caught, outcome.rejected, cost, sizes[number]))
    size = sizes[initiative.number]
    recorded = {outcome.step for outcome in outcomes}
    not_planned = set(steps_not_planned(session, [initiative.id]).get(initiative.id, []))
    steps = []
    for step in REVIEWED_STEPS:
        like = sorted(observed.get(step, []), key=lambda seen: (size_distance(size, seen.size), -seen.initiative))[:NEAREST]
        mine = own.get(step)
        history = step_history(like)
        steps.append(
            schemas.StepRecommendation(
                step=step,
                note=history_note(step, history, recorded),
                history=history,
                planned=step not in not_planned,
                outcome=None if mine is None else outcome_view(mine),
                cost=costs.get((initiative.number, step)),
            )
        )
    return schemas.InitiativeStepRecommendations(
        number=initiative.number,
        title=initiative.name,
        unit=weights.unit,
        issues=size.issues,
        repos=size.repos,
        rule=schemas.RuleInForce(statement=rule),
        rule_decides=True,
        steps=steps,
    )


def issue_depths(session: Session, numbers: Collection[int]) -> dict[int, tuple[PlanningDepth, list[str]]]:
    """Each issue's depth by its number, read from the kinds of document it holds, with those documents' names."""
    held: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for number, name, kind in session.execute(
        select(models.Document.record_number, models.Document.name, models.Document.kind).where(
            models.Document.record_number.in_(list(numbers))
        )
    ):
        held[number].append((name, kind))
    depths: dict[int, tuple[PlanningDepth, list[str]]] = {}
    for number in numbers:
        kinds = {kind for _, kind in held.get(number, [])}
        depth: PlanningDepth = next((marked for kind, marked in DEPTH_BY_DOCUMENT if kind in kinds), 'one_shot')
        depths[number] = (depth, sorted(name for name, _ in held.get(number, [])))
    return depths


def issue_steps(session: Session, issue: models.Issue, rule: str | None) -> schemas.IssueSteps:
    """One issue's depth, and what the completed issues nearest it cost at each depth."""
    history = read_history(session)
    target = likenesses(session, [issue.number])[issue.number]
    like = reference_class(history, target)
    depths = issue_depths(session, [issue.number, *(record.number for record in like)])
    by_depth: dict[PlanningDepth, list[int]] = defaultdict(list)
    for record in like:
        by_depth[depths[record.number][0]].append(record.number)
    rows = []
    for _, depth in (*DEPTH_BY_DOCUMENT, ('', 'one_shot')):
        numbers = by_depth.get(depth, [])
        costs = [weighted_cost(history.amounts[number], history.weights.kinds) for number in numbers]
        rows.append(
            schemas.DepthHistory(
                depth=depth, issues=len(numbers), like_numbers=numbers, cost_p50=statistics.median(costs) if costs else None
            )
        )
    depth, documents = depths[issue.number]
    return schemas.IssueSteps(
        number=issue.number,
        title=issue.title,
        status=issue.status,
        depth=depth,
        documents=documents,
        recommendation=None,
        note="no catch recorded for an issue's depth: the rule decides",
        unit=history.weights.unit,
        history=rows,
        rule=schemas.RuleInForce(statement=rule),
        rule_decides=True,
    )


def record_step_outcome(
    session: Session, initiative: models.Initiative, step: ReviewedStep, written: schemas.StepOutcomeWrite, actor: str
) -> models.StepOutcome:
    """Write the step's outcome on the initiative, replacing the counts a write before it left, in one statement two writers cannot race."""
    outcome = models.StepOutcome
    counts = {'accepted': written.accepted, 'changed': written.changed, 'rejected': written.rejected, 'recorded_by': actor}
    upsert = (
        insert(outcome)
        .values(initiative_number=initiative.number, step=step, **counts)
        .on_conflict_do_update(index_elements=[outcome.initiative_number, outcome.step], set_={**counts, 'recorded_ts': func.now()})
        .returning(outcome)
    )
    return session.scalars(upsert, execution_options={'populate_existing': True}).one()
