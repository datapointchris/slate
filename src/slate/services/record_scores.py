"""Each open slot's score: benefit over cost as a payback rate, with focus and age, as Slurm's multifactor priority sums them.

The score is cost of delay divided by duration, Reinertsen's CD3, as SAFe's WSJF uses it. Benefit
is judged per week in the declared cost unit, and cost is the record's estimate left to spend in
the same unit, so `benefit / cost` is a payback rate: 1.0 pays back in a week. A score is the
weighted sum of three log2 factors, each weight from the weights in force:

- `delay_cost_over_cost`: log2 of the payback rate, floored at `RATE_FLOOR`
- `focus`: log2 of the mean focus factor, `2^(-usage/share)`, of the pursuits the record reaches
- `age`: log2 of one plus the weeks since the record was created

Nothing here is stored except by `place`, which an upkeep finish calls. Five edge cases each have a
row in the bands' decision table, and `docs/weights.md` gives it:

- no benefit judged: unscored, after every scored slot
- benefit 0: the rate sits at its floor, below every payback faster than 1024 weeks
- no estimate, others exist: the median of the open records of its kind stands in
- no estimate anywhere: cost 1, so benefit alone orders it
- spent past its median: cost is a tenth of its p90

An initiative is one slot. Its cost is its open issues' remaining estimates. An issue inside it takes
its score unless the issue's own is higher. A blocker takes the most valuable score among what waits
on it at any depth, as `services/issue_readiness.py` inherits priority.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.record import Kind
from slate.schemas.record_scores import Band
from slate.schemas.record_scores import CostBasis
from slate.schemas.record_scores import FactorName
from slate.services.estimates import latest_estimates
from slate.services.estimates import reach_amounts
from slate.services.estimates import read_work_tree
from slate.services.estimates import weighted
from slate.services.focus_standing import drawn_output
from slate.services.focus_standing import filled_shares
from slate.services.focus_standing import pursuit_figures
from slate.services.focus_standing import pursuits_listed
from slate.services.focus_standing import pursuits_reached
from slate.services.focus_standing import usage_window
from slate.services.focuses import focus_in_force
from slate.services.weights import WeightsInForce
from slate.services.weights import weights_in_force

logger = structlog.get_logger()

# A benefit of 0 sorts below every payback faster than 1024 weeks, and log2 of it stays finite.
RATE_FLOOR = 2**-10
# A share of 0 reads a focus factor of 0, which log2 would make -inf.
FOCUS_FLOOR = 2**-10
# A cost of 0, from weights that weigh every kind at 0, would divide by zero.
COST_FLOOR = 1e-9
# Past its median, a record still costs this share of its p90.
PAST_MEDIAN_SHARE = 0.1
# With no focus in force, every slot reads 1, which log2 makes 0. A record reaching no pursuit with a
# share reads as one at its share.
NO_FOCUS_FACTOR = 1.0
NO_PURSUIT_FACTOR = 0.5
# The bands' edges, in weeks to pay back.
WEEK = 1.0
MONTH = 52 / 12
QUARTER = 13.0
FACTOR_NAMES: tuple[FactorName, ...] = ('delay_cost_over_cost', 'focus', 'age')


# --- the decision table: pure functions of one slot's numbers


@dataclass(frozen=True)
class StandIn:
    """The p50 and p90 a cost reads: the record's own estimate, or the median of open records of its kind."""

    p50: float
    p90: float
    basis: CostBasis


@dataclass(frozen=True)
class Cost:
    amount: float
    basis: CostBasis


def cost_of(stand_in: StandIn | None, spent: float) -> Cost:
    """What is left to spend, never below a tenth of the p90, or 1 where nothing estimates it."""
    if stand_in is None:
        return Cost(1.0, 'no_estimate')
    amount = max(stand_in.p50 - spent, PAST_MEDIAN_SHARE * stand_in.p90, COST_FLOOR)
    return Cost(amount, 'past_median' if spent >= stand_in.p50 else stand_in.basis)


def payback_band(benefit: float, rate: float) -> Band:
    if benefit == 0:
        return 'no_benefit'
    weeks = 1 / rate
    if weeks <= WEEK:
        return 'week'
    if weeks <= MONTH:
        return 'month'
    if weeks <= QUARTER:
        return 'quarter'
    return 'longer'


@dataclass(frozen=True)
class Scored:
    """One record's own score, and the factors and rate behind it."""

    value: float
    rate: float
    band: Band
    cost: Cost
    factors: dict[FactorName, float]


def score_of(benefit: float, cost: Cost, focus_factor: float, age_weeks: float, weights: schemas.ScoreWeights) -> Scored:
    rate = max(benefit / cost.amount, RATE_FLOOR)
    factors: dict[FactorName, float] = {
        'delay_cost_over_cost': math.log2(rate),
        'focus': math.log2(max(focus_factor, FOCUS_FLOOR)),
        'age': math.log2(1 + max(age_weeks, 0.0)),
    }
    value = sum(getattr(weights, name) * factor for name, factor in factors.items())
    return Scored(value, rate, payback_band(benefit, rate), cost, factors)


def needs_placing(placed: float | None, effective: float | None, threshold: float) -> bool:
    """Whether a slot moves: it gained or lost a score, or its score moved more than the threshold from where it was placed."""
    if effective is None or placed is None:
        return effective != placed
    return abs(effective - placed) > threshold


def cost_note(cost: Cost, kind: Kind) -> str:
    match cost.basis:
        case 'median_of_open':
            return f'cost: the median of open {kind}s stands in'
        case 'no_estimate':
            return 'cost: no estimate, benefit alone orders it'
        case 'past_median':
            return 'cost: past its median estimate'
        case 'estimate':
            return 'cost: its estimate less what it spent'


# --- the inputs, read once for every open record


@dataclass(frozen=True)
class OpenRecord:
    """An open issue, active initiative or idea, as the scores read it. `initiative` is an issue's active initiative's number."""

    number: int
    kind: Kind
    created_ts: dt.datetime
    benefit: float | None
    reason: str | None
    placed_score: float | None
    placed_ts: dt.datetime | None
    initiative: int | None = None
    issue_id: UUID | None = None
    parent_id: UUID | None = None


@dataclass
class ScoreInputs:
    weights: WeightsInForce
    records: dict[int, OpenRecord]
    # The pursuit factors of the focus in force by pursuit number, or None where no focus is in force.
    pursuit_factors: dict[int, float] | None
    pursuits: dict[int, list[int]]
    estimates: dict[int, models.RecordEstimate]
    spent: dict[int, float]
    medians: dict[Kind, StandIn]
    # Each open issue in an active initiative, by the initiative's number.
    initiative_issues: dict[int, list[int]] = field(default_factory=dict)
    # The open issues and parents waiting on each open issue, by number.
    waiters: dict[int, list[int]] = field(default_factory=dict)


def scorable_records(session: Session) -> dict[int, OpenRecord]:
    """Read each active initiative, each idea, and each unclosed issue outside a someday initiative."""
    initiatives = {
        row.id: row
        for row in session.execute(
            select(models.Initiative.id, models.Initiative.number, models.Initiative.status, models.Initiative.created_ts)
        )
    }
    judged = {
        row.number: row
        for row in session.execute(
            select(
                models.Record.number,
                models.Record.benefit_per_week,
                models.Record.benefit_reason,
                models.Record.placed_score,
                models.Record.placed_ts,
            ).where(models.Record.kind.in_([Kind.ISSUE, Kind.INITIATIVE, Kind.IDEA]))
        )
    }

    def record(number: int, kind: Kind, created_ts: dt.datetime, **more) -> OpenRecord:
        row = judged[number]
        return OpenRecord(number, kind, created_ts, row.benefit_per_week, row.benefit_reason, row.placed_score, row.placed_ts, **more)

    found = {row.number: record(row.number, Kind.INITIATIVE, row.created_ts) for row in initiatives.values() if row.status == 'active'}
    for number, created_ts in session.execute(select(models.Idea.number, models.Idea.created_ts)):
        found[number] = record(number, Kind.IDEA, created_ts)
    issues = session.execute(
        select(models.Issue.id, models.Issue.number, models.Issue.initiative_id, models.Issue.parent_id, models.Issue.created_ts).where(
            models.Issue.status.not_in(CLOSED_ISSUE_STATUSES)
        )
    )
    for row in issues:
        initiative = initiatives.get(row.initiative_id)
        if initiative is not None and initiative.status == 'someday':
            continue
        active = initiative.number if initiative is not None and initiative.status == 'active' else None
        found[row.number] = record(row.number, Kind.ISSUE, row.created_ts, initiative=active, issue_id=row.id, parent_id=row.parent_id)
    return found


def unscored_slots(records: Mapping[int, OpenRecord]) -> list[int]:
    """Each slot with no benefit judged: an active initiative, an idea, or an issue in no active initiative."""
    return sorted(
        number for number, record in records.items() if record.benefit is None and (record.kind != Kind.ISSUE or record.initiative is None)
    )


def focus_factors(session: Session, now: dt.datetime, zone: str) -> dict[int, float] | None:
    """Each pursuit's factor against the focus in force, as `focus_standing` reads it, or None where no focus is in force."""
    focus = focus_in_force(session, now, zone)
    if focus is None:
        return None
    drawn = drawn_output(session, usage_window(focus.started_ts, now))
    pursuits = pursuits_listed(session, drawn.output)
    figures = pursuit_figures(drawn, [pursuit.number for pursuit in pursuits], filled_shares(focus, pursuits))
    return {number: figure.factor for number, figure in figures.items() if figure.factor is not None}


def estimate_stand_in(estimate: models.RecordEstimate | None, weights: WeightsInForce) -> StandIn | None:
    """The estimate's p50 and p90 in the weights in force, re-weighted from its kinds where it counted in others."""
    if estimate is None or estimate.cost_p50 is None or estimate.cost_p90 is None:
        return None
    if estimate.weights_id == weights.id:
        return StandIn(estimate.cost_p50, estimate.cost_p90, 'estimate')
    p50 = sum(weights.kinds.get(kind.kind, 0.0) * kind.p50 for kind in estimate.kinds)
    p90 = sum(weights.kinds.get(kind.kind, 0.0) * kind.p90 for kind in estimate.kinds)
    return StandIn(p50, p90, 'estimate')


def open_medians(
    records: Mapping[int, OpenRecord], estimates: Mapping[int, models.RecordEstimate], weights: WeightsInForce
) -> dict[Kind, StandIn]:
    by_kind: dict[Kind, list[StandIn]] = defaultdict(list)
    for number, record in records.items():
        if (stand_in := estimate_stand_in(estimates.get(number), weights)) is not None:
            by_kind[record.kind].append(stand_in)
    return {
        kind: StandIn(statistics.median(s.p50 for s in found), statistics.median(s.p90 for s in found), 'median_of_open')
        for kind, found in by_kind.items()
    }


def read_score_inputs(session: Session, now: dt.datetime, zone: str) -> ScoreInputs:
    weights = weights_in_force(session)
    records = scorable_records(session)
    estimates = latest_estimates(session, list(records))
    tree = read_work_tree(session)
    spent = {number: weighted(amounts, weights.kinds) for number, amounts in reach_amounts(session, weights.kinds, tree).items()}
    inputs = ScoreInputs(
        weights=weights,
        records=records,
        pursuit_factors=focus_factors(session, now, zone),
        pursuits=pursuits_reached(session, list(records)),
        estimates=estimates,
        spent=spent,
        medians=open_medians(records, estimates, weights),
    )
    by_id = {record.issue_id: record.number for record in records.values() if record.issue_id is not None}
    for record in records.values():
        if record.kind == Kind.ISSUE and record.initiative is not None:
            inputs.initiative_issues.setdefault(record.initiative, []).append(record.number)
        if record.parent_id in by_id:
            inputs.waiters.setdefault(by_id[record.parent_id], []).append(record.number)
    for issue_id, depends_on_id in session.execute(select(models.IssueDependency.issue_id, models.IssueDependency.depends_on_id)):
        if issue_id in by_id and depends_on_id in by_id:
            inputs.waiters.setdefault(by_id[depends_on_id], []).append(by_id[issue_id])
    return inputs


# --- scoring every open record


@dataclass(frozen=True)
class RecordScoring:
    """One open record's own score, where judged, and where the order would place it."""

    record: OpenRecord
    own: Scored | None
    focus_factor: float
    age_weeks: float
    spent: float
    effective: float | None
    inherited_from: int | None


def record_focus_factor(inputs: ScoreInputs, number: int) -> float:
    if inputs.pursuit_factors is None:
        return NO_FOCUS_FACTOR
    factors = [inputs.pursuit_factors[pursuit] for pursuit in inputs.pursuits.get(number, []) if pursuit in inputs.pursuit_factors]
    return statistics.fmean(factors) if factors else NO_PURSUIT_FACTOR


def record_cost(inputs: ScoreInputs, record: OpenRecord) -> Cost:
    """An initiative with open issues costs what its issues have left. Any other record costs what it has left."""
    issues = inputs.initiative_issues.get(record.number, []) if record.kind == Kind.INITIATIVE else []
    own_or_median = {number: estimate_stand_in(inputs.estimates.get(number), inputs.weights) for number in issues}
    if any(stand_in is not None for stand_in in own_or_median.values()) or (issues and Kind.ISSUE in inputs.medians):
        costs = [cost_of(own_or_median[number] or inputs.medians.get(Kind.ISSUE), inputs.spent.get(number, 0.0)) for number in issues]
        basis: CostBasis = 'median_of_open' if any(own_or_median[number] is None for number in issues) else 'estimate'
        return Cost(sum(cost.amount for cost in costs), basis)
    stand_in = estimate_stand_in(inputs.estimates.get(record.number), inputs.weights) or inputs.medians.get(record.kind)
    return cost_of(stand_in, inputs.spent.get(record.number, 0.0))


def own_score(inputs: ScoreInputs, record: OpenRecord, now: dt.datetime) -> tuple[Scored | None, float, float]:
    factor = record_focus_factor(inputs, record.number)
    age = (now - record.created_ts).total_seconds() / dt.timedelta(weeks=1).total_seconds()
    if record.benefit is None:
        return None, factor, age
    return score_of(record.benefit, record_cost(inputs, record), factor, age, inputs.weights.score), factor, age


@dataclass
class Scores:
    inputs: ScoreInputs
    by_number: dict[int, RecordScoring]

    def unscored_slots(self) -> list[int]:
        return unscored_slots(self.inputs.records)


def score_all(session: Session, now: dt.datetime, zone: str) -> Scores:
    inputs = read_score_inputs(session, now, zone)
    owned = {number: own_score(inputs, record, now) for number, record in inputs.records.items()}

    def value(number: int | None) -> float | None:
        if number is None or number not in owned or owned[number][0] is None:
            return None
        scored = owned[number][0]
        return None if scored is None else scored.value

    def slot_value(record: OpenRecord) -> tuple[float | None, int | None]:
        own, through = value(record.number), None
        if record.kind == Kind.ISSUE and (initiative := value(record.initiative)) is not None and (own is None or initiative > own):
            own, through = initiative, record.initiative
        return own, through

    effective: dict[int, tuple[float | None, int | None]] = {}
    walking: set[int] = set()

    def place(number: int) -> tuple[float | None, int | None]:
        if number in effective:
            return effective[number]
        if number in walking:
            return None, None
        walking.add(number)
        best, through = slot_value(inputs.records[number])
        for waiter in inputs.waiters.get(number, []):
            raised, _ = place(waiter)
            if raised is not None and (best is None or raised > best):
                best, through = raised, waiter
        walking.discard(number)
        effective[number] = (best, through)
        return best, through

    by_number = {}
    for number, record in inputs.records.items():
        best, through = place(number)
        scored, factor, age = owned[number]
        by_number[number] = RecordScoring(record, scored, factor, age, inputs.spent.get(number, 0.0), best, through)
    return Scores(inputs, by_number)


# --- reading one record's score, and placing every slot


def record_note(record: OpenRecord, scored: Scored | None) -> str:
    if scored is None:
        return 'unscored: no benefit judged yet'
    if scored.band == 'no_benefit':
        return f'no benefit: {record.reason}'
    return cost_note(scored.cost, record.kind)


def score_view(scores: Scores, number: int) -> schemas.RecordScore | None:
    """One open record's score as `slate show` prints it, or None for a closed or shelved record."""
    scoring = scores.by_number.get(number)
    if scoring is None:
        return None
    record, scored, weights = scoring.record, scoring.own, scores.inputs.weights
    factors = []
    if scored is not None:
        factors = [
            schemas.ScoreFactor(
                name=name,
                value=scored.factors[name],
                weight=getattr(weights.score, name),
                weighted=getattr(weights.score, name) * scored.factors[name],
            )
            for name in FACTOR_NAMES
        ]
    return schemas.RecordScore(
        benefit_per_week=record.benefit,
        benefit_reason=record.reason,
        unit=weights.unit,
        score=None if scored is None else scored.value,
        effective_score=scoring.effective,
        inherited_from=scoring.inherited_from,
        band='unscored' if scored is None else scored.band,
        rate=None if scored is None else scored.rate,
        cost=None if scored is None else scored.cost.amount,
        cost_basis=None if scored is None else scored.cost.basis,
        spent=scoring.spent,
        factors=factors,
        placed_score=record.placed_score,
        placed_ts=record.placed_ts,
        note=record_note(record, scored),
    )


def record_score(session: Session, number: int, now: dt.datetime, zone: str) -> schemas.RecordScore | None:
    return score_view(score_all(session, now, zone), number)


@dataclass(frozen=True)
class Placement:
    number: int
    placed_from: float | None
    placed_at: float | None


def place(session: Session, scores: Scores, now: dt.datetime, numbers: Collection[int] | None = None) -> list[Placement]:
    """Write `placed_score` on each open record whose effective score moved past the replace threshold. An upkeep finish alone calls it."""
    threshold = scores.inputs.weights.score.replace_threshold
    moved = [
        Placement(number, scoring.record.placed_score, scoring.effective)
        for number, scoring in sorted(scores.by_number.items())
        if (numbers is None or number in numbers) and needs_placing(scoring.record.placed_score, scoring.effective, threshold)
    ]
    if not moved:
        return []
    records = {
        record.number: record
        for record in session.scalars(select(models.Record).where(models.Record.number.in_([m.number for m in moved])))
    }
    for placement in moved:
        record = records[placement.number]
        record.placed_score, record.placed_ts = placement.placed_at, now
    session.flush()
    logger.info('slots_placed', placed=len(moved), threshold=threshold)
    return moved
