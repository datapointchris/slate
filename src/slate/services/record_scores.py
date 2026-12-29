"""Each open slot's score: benefit over cost as a payback rate, with focus and age, as Slurm's multifactor priority sums them.

The score is cost of delay divided by duration, Reinertsen's CD3, as SAFe's WSJF uses it. Benefit
is judged per week in the declared cost unit, and cost is the record's estimate left to spend in
the same unit, so `benefit / cost` is a payback rate: 1.0 pays back in a week. A score is the
weighted sum of three log2 factors, each weight from the weights in force:

- `delay_cost_over_cost`: log2 of the payback rate, floored at `RATE_FLOOR`
- `focus`: log2 of the mean focus factor, `2^(-usage/share)`, of the pursuits the record reaches
- `age`: log2 of one plus the weeks since the record was created

Nothing here is stored except by `place`, which an upkeep finish calls. `score_all` derives every
score once and holds the derivation in the process for each read after it, until a write commits,
as `ScoresMemo` says. Each edge case has a row in the decision table that `docs/weights.md` gives:

- no benefit judged, or one judged in a unit other than the one in force: unscored, after every scored slot
- benefit 0: the rate sits at its floor, below every payback faster than 1024 weeks
- no estimate, while open records of its kind have one: their median stands in
- no estimate, while only open records of other kinds have one: the median of every open record stands in
- no estimate anywhere: cost 1 for every slot, so benefit alone orders them
- every cost: never below a tenth of its p90, which is all a record has left once it spends past its median

An initiative is one slot. Its cost is what its root issues have left, each open issue in it whose
parent is not. An issue inside it takes its score. A pinned issue is a slot of its own, and so is
one whose own score is higher than the initiative's placed score, as `holding_slot` in
`services/issue_readiness.py` decides. A blocker takes the most valuable score among what waits on
it at any depth, along the edges that `issue_waiters` in `services/issue_readiness.py` gives.

`place` writes an issue inside its initiative's slot at that slot's placed score exactly, raised or
not, so the queue reads an issue placed above its initiative as one that left the slot.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
import threading
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from itertools import chain
from typing import NamedTuple
from typing import get_args
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import URL
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.database.session import unpooled_engine
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.record import Kind
from slate.schemas.iana_zone import shared_zone_name
from slate.schemas.record_scores import Band
from slate.schemas.record_scores import CostBasis
from slate.schemas.record_scores import FactorName
from slate.services import read_derivations
from slate.services.cost_amounts import weighted_cost
from slate.services.estimates import latest_estimates
from slate.services.estimates import reach_amounts
from slate.services.focus_standing import drawn_cost
from slate.services.focus_standing import filled_shares
from slate.services.focus_standing import pursuit_figures
from slate.services.focus_standing import pursuits_listed
from slate.services.focus_standing import pursuits_reached
from slate.services.focus_standing import usage_window
from slate.services.focuses import focus_in_force
from slate.services.queue_slots import holding_slot
from slate.services.queue_slots import issue_waiters
from slate.services.trail_marks import TrailMark
from slate.services.trail_marks import committed_since
from slate.services.trail_marks import mark_trail
from slate.services.weights import DEFAULTS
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
FACTOR_NAMES: tuple[FactorName, ...] = get_args(FactorName)
if set(FACTOR_NAMES) != set(schemas.ScoreWeights.model_fields) - {'replace_threshold'}:
    raise RuntimeError(f'FactorName names {FACTOR_NAMES}, and ScoreWeights weighs {sorted(schemas.ScoreWeights.model_fields)}')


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
    values: dict[FactorName, float] = {
        'delay_cost_over_cost': math.log2(rate),
        'focus': math.log2(max(focus_factor, FOCUS_FLOOR)),
        'age': math.log2(1 + max(age_weeks, 0.0)),
    }
    factors = {name: values[name] for name in FACTOR_NAMES}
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
        case 'median_of_all_open':
            return f'cost: no open {kind} has an estimate, so the median of every open record stands in'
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
    benefit_unit: str | None
    placed_score: float | None
    placed_ts: dt.datetime | None
    initiative: int | None = None
    issue_id: UUID | None = None
    parent_id: UUID | None = None
    pinned: bool = False

    @property
    def slot_without_own_score(self) -> int:
        """The slot holding the record while it has no score of its own: an issue's active initiative's, unless pinned, else its own.

        A judged issue scoring higher than its initiative holds its own slot instead, which `score_all` decides.
        """
        return holding_slot(self.number, self.initiative, self.pinned, None, None)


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
    median_of_all: StandIn | None
    # Each root issue of an active initiative, by the initiative's number: an open issue in it whose parent is not.
    initiative_roots: dict[int, list[int]] = field(default_factory=dict)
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
                models.Record.benefit_unit,
                models.Record.placed_score,
                models.Record.placed_ts,
                models.Record.pinned_ts,
            ).where(models.Record.kind.in_([Kind.ISSUE, Kind.INITIATIVE, Kind.IDEA]))
        )
    }

    def record(number: int, kind: Kind, created_ts: dt.datetime, **more) -> OpenRecord:
        row = judged[number]
        return OpenRecord(
            number,
            kind,
            created_ts,
            row.benefit_per_week,
            row.benefit_reason,
            row.benefit_unit,
            row.placed_score,
            row.placed_ts,
            pinned=row.pinned_ts is not None,
            **more,
        )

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


def judged_in(record: OpenRecord, unit: str) -> bool:
    return record.benefit is not None and record.benefit_unit == unit


def unscored_slots(records: Mapping[int, OpenRecord], unit: str) -> list[int]:
    """Each slot with no benefit judged in `unit`: an active initiative, an idea, or an issue that holds its own slot."""
    return sorted(number for number, record in records.items() if not judged_in(record, unit) and record.slot_without_own_score == number)


def focus_factors(session: Session, now: dt.datetime, zone: str) -> dict[int, float] | None:
    """Each pursuit's factor against the focus in force, as `focus_standing` reads it, or None where no focus is in force."""
    focus = focus_in_force(session, now, zone)
    if focus is None:
        return None
    drawn = drawn_cost(session, usage_window(focus.started_ts, now))
    pursuits = pursuits_listed(session, drawn.cost)
    figures = pursuit_figures(drawn, [pursuit.number for pursuit in pursuits], filled_shares(focus, pursuits))
    return {number: figure.factor for number, figure in figures.items() if figure.factor is not None}


def estimate_stand_in(estimate: models.RecordEstimate | None, weights: WeightsInForce) -> StandIn | None:
    """The estimate's p50 and p90 in the weights in force, re-weighted from its kinds where it counted in others."""
    if estimate is None or estimate.cost_p50 is None or estimate.cost_p90 is None:
        return None
    if estimate.weights_id == weights.id:
        return StandIn(estimate.cost_p50, estimate.cost_p90, 'estimate')
    if not any(kind.kind in weights.kinds for kind in estimate.kinds):
        return None
    p50 = sum(weights.kinds.get(kind.kind, 0.0) * kind.p50 for kind in estimate.kinds)
    p90 = sum(weights.kinds.get(kind.kind, 0.0) * kind.p90 for kind in estimate.kinds)
    return StandIn(p50, p90, 'estimate')


def median_of(found: list[StandIn], basis: CostBasis) -> StandIn:
    return StandIn(statistics.median(s.p50 for s in found), statistics.median(s.p90 for s in found), basis)


def open_medians(
    records: Mapping[int, OpenRecord], estimates: Mapping[int, models.RecordEstimate], weights: WeightsInForce
) -> tuple[dict[Kind, StandIn], StandIn | None]:
    """The median estimate of the open records of each kind, and of every open record, or None where none has one."""
    by_kind: dict[Kind, list[StandIn]] = defaultdict(list)
    for number, record in records.items():
        if (stand_in := estimate_stand_in(estimates.get(number), weights)) is not None:
            by_kind[record.kind].append(stand_in)
    every = list(chain.from_iterable(by_kind.values()))
    return (
        {kind: median_of(found, 'median_of_open') for kind, found in by_kind.items()},
        median_of(every, 'median_of_all_open') if every else None,
    )


def read_score_inputs(session: Session, now: dt.datetime, zone: str) -> ScoreInputs:
    weights = weights_in_force(session)
    records = scorable_records(session)
    estimates = latest_estimates(session, list(records))
    spent = {number: weighted_cost(amounts, weights.kinds) for number, amounts in reach_amounts(session, weights.kinds).items()}
    medians, median_of_all = open_medians(records, estimates, weights)
    inputs = ScoreInputs(
        weights=weights,
        records=records,
        pursuit_factors=focus_factors(session, now, zone),
        pursuits=pursuits_reached(session, list(records)),
        estimates=estimates,
        spent=spent,
        medians=medians,
        median_of_all=median_of_all,
    )
    issues = {record.issue_id: record for record in records.values() if record.issue_id is not None}
    for record in issues.values():
        parent = issues.get(record.parent_id) if record.parent_id is not None else None
        if record.initiative is not None and (parent is None or parent.initiative != record.initiative):
            inputs.initiative_roots.setdefault(record.initiative, []).append(record.number)
    edges = [
        (row.issue_id, row.depends_on_id)
        for row in session.execute(select(models.IssueDependency.issue_id, models.IssueDependency.depends_on_id))
    ]
    waiting_on = issue_waiters({issue_id: record.parent_id for issue_id, record in issues.items()}, edges, issues.keys())
    inputs.waiters = {issues[issue_id].number: [issues[waiter].number for waiter in waiters] for issue_id, waiters in waiting_on.items()}
    return inputs


# --- scoring every open record


@dataclass(frozen=True)
class RecordScoring:
    """One open record's own score, where judged, and where the order would place it.

    `effective_band` is the band of the score `effective` took, and `unscored` where it took none.
    The next finish places the record in `slot`, at `placing_at`: `effective` where `slot` is its
    own, else that slot's placed score. `moves` says whether that finish writes it.
    """

    record: OpenRecord
    own: Scored | None
    focus_factor: float
    age_weeks: float
    spent: float
    effective: float | None
    inherited_from: int | None
    effective_band: Band = 'unscored'
    slot: int = 0
    placing_at: float | None = None
    moves: bool = False


def record_focus_factor(inputs: ScoreInputs, number: int) -> float:
    if inputs.pursuit_factors is None:
        return NO_FOCUS_FACTOR
    factors = [inputs.pursuit_factors[pursuit] for pursuit in inputs.pursuits.get(number, []) if pursuit in inputs.pursuit_factors]
    return statistics.fmean(factors) if factors else NO_PURSUIT_FACTOR


def stand_in_for(inputs: ScoreInputs, number: int, kind: Kind) -> StandIn | None:
    """A record's own estimate, else the median of the open records of its kind, else the median of every open record."""
    return estimate_stand_in(inputs.estimates.get(number), inputs.weights) or inputs.medians.get(kind) or inputs.median_of_all


def record_cost(inputs: ScoreInputs, record: OpenRecord) -> Cost:
    """An active initiative with open issues costs what its roots have left. Any other record costs what it has left.

    Each root's spend and estimate cover its tree, so summing the roots counts each issue once.
    """
    roots = inputs.initiative_roots.get(record.number, []) if record.kind == Kind.INITIATIVE else []
    stand_ins = [stand_in_for(inputs, number, Kind.ISSUE) for number in roots]
    if roots and all(stand_in is not None for stand_in in stand_ins):
        costs = [cost_of(stand_in, inputs.spent.get(number, 0.0)) for number, stand_in in zip(roots, stand_ins, strict=True)]
        bases = {stand_in.basis for stand_in in stand_ins if stand_in is not None}
        basis: CostBasis = next((weaker for weaker in ('median_of_all_open', 'median_of_open') if weaker in bases), 'estimate')
        return Cost(sum(cost.amount for cost in costs), basis)
    return cost_of(stand_in_for(inputs, record.number, record.kind), inputs.spent.get(record.number, 0.0))


def own_score(inputs: ScoreInputs, record: OpenRecord, now: dt.datetime) -> tuple[Scored | None, float, float]:
    factor = record_focus_factor(inputs, record.number)
    age = (now - record.created_ts).total_seconds() / dt.timedelta(weeks=1).total_seconds()
    if record.benefit is None or record.benefit_unit != inputs.weights.unit:
        return None, factor, age
    return score_of(record.benefit, record_cost(inputs, record), factor, age, inputs.weights.score), factor, age


@dataclass
class Scores:
    inputs: ScoreInputs
    by_number: dict[int, RecordScoring]

    def unscored_slots(self) -> list[int]:
        return unscored_slots(self.inputs.records, self.inputs.weights.unit)

    def of(self, number: int) -> RecordScoring | None:
        """An open record's scoring, or None for a closed or shelved record, which has no score."""
        return self.by_number.get(number)


class Effective(NamedTuple):
    """Where the order would place a record: the score, its band, and the record whose score it took, where not its own."""

    value: float | None
    band: Band
    through: int | None


UNSCORED_EFFECTIVE = Effective(None, 'unscored', None)


def derive_scores(session: Session, now: dt.datetime, zone: str) -> Scores:
    inputs = read_score_inputs(session, now, zone)
    threshold = inputs.weights.score.replace_threshold
    owned = {number: own_score(inputs, record, now) for number, record in inputs.records.items()}

    def own_effective(number: int | None) -> Effective:
        scored = owned[number][0] if number is not None and number in owned else None
        return UNSCORED_EFFECTIVE if scored is None else Effective(scored.value, scored.band, None)

    def placed_after_finish(initiative: int) -> float | None:
        """An initiative's placed score once the next finish places it. Nothing waits on an initiative, so it places its own score."""
        placed, own = inputs.records[initiative].placed_score, own_effective(initiative).value
        return own if needs_placing(placed, own, threshold) else placed

    def held_in(record: OpenRecord, score: float | None) -> int:
        """The slot `holding_slot` holds the record in, at `score`, against its initiative as the next finish places it."""
        if record.initiative is None:
            return record.number
        return holding_slot(record.number, record.initiative, record.pinned, score, placed_after_finish(record.initiative))

    slots = {number: held_in(record, own_effective(number).value) for number, record in inputs.records.items()}

    def slot_effective(record: OpenRecord) -> Effective:
        slot = slots[record.number]
        held = own_effective(slot)
        return held if slot == record.number or held.value is None else held._replace(through=slot)

    effective: dict[int, Effective] = {}
    walking: set[int] = set()

    def place(number: int) -> Effective:
        if number in effective:
            return effective[number]
        if number in walking:
            return UNSCORED_EFFECTIVE
        walking.add(number)
        best = slot_effective(inputs.records[number])
        for waiter in inputs.waiters.get(number, []):
            raised = place(waiter)
            if raised.value is not None and (best.value is None or raised.value > best.value):
                best = raised._replace(through=waiter)
        walking.discard(number)
        effective[number] = best
        return best

    by_number = {}
    for number, record in inputs.records.items():
        best = place(number)
        scored, factor, age = owned[number]
        slot = slots[number]
        if slot == number:
            placing_at = best.value
            moves = held_in(record, record.placed_score) != number or needs_placing(record.placed_score, placing_at, threshold)
        else:
            placing_at = placed_after_finish(slot)
            moves = placing_at != record.placed_score
        by_number[number] = RecordScoring(
            record, scored, factor, age, inputs.spent.get(number, 0.0), best.value, best.through, best.band, slot, placing_at, moves
        )
    return Scores(inputs, by_number)


# --- one derivation held for every read until a write commits

# A score drifts with its age factor and its usage window, so a derivation serves reads for this long at most.
HELD_FOR = dt.timedelta(minutes=1)


@dataclass(frozen=True)
class HeldScores:
    mark: TrailMark
    day: dt.date
    derived_at: dt.datetime
    scores: Scores

    def serves(self, day: dt.date, now: dt.datetime) -> bool:
        return self.day == day and abs(now - self.derived_at) <= HELD_FOR


@dataclass
class Derivation:
    """One derivation for a zone and a day. Each reader aboard takes its scores, or raises its error."""

    ended: threading.Event = field(default_factory=threading.Event)
    held: HeldScores | None = None
    error: BaseException | None = None

    def scores(self) -> Scores:
        self.ended.wait()
        if self.error is not None:
            raise self.error
        if self.held is None:
            raise RuntimeError('a derivation ended with neither scores nor an error')
        return self.held.scores


class ScoresMemo:
    """One derivation of every score for each zone, which every read takes until a write commits.

    A score depends on the committed rows and on `now`. `committed_since` tells whether any write
    has committed since the derivation's mark. `now` reaches a score through its age, through the
    usage window, and through the day in the reader's zone, which decides the focus in force. So a
    derivation serves reads on its own day, for at most `HELD_FOR`. Every link to one zone, such as
    `US/Eastern` and `America/New_York`, shares one derivation under `shared_zone_name`.

    Readers that miss board the next derivation for their zone and day, as writers share a group
    commit. The reader that opens it leads it once the zone's last derivation ends. The leader
    closes boarding before it takes its mark, so the mark covers every commit that a reader aboard
    saw. A failed derivation hands its error to each reader aboard, so none of them derives again.

    A derivation runs on `unpooled_engine`, so it never waits for a pooled connection that a
    waiting reader holds. Its session never commits, and its rows stay loaded once it closes. So no
    commit in a reader's session expires what the memo holds. A transaction that has written
    derives in its own session, because it reads its own rows, and holds nothing.
    """

    def __init__(self) -> None:
        self.guard = threading.Lock()
        self.deriving: dict[str, threading.Lock] = {}
        self.boarding: dict[tuple[str, dt.date], Derivation] = {}
        self.held: dict[str, HeldScores] = {}

    def scores(self, session: Session, now: dt.datetime, zone: str) -> Scores:
        zone = shared_zone_name(zone)
        day = now.astimezone(ZoneInfo(zone)).date()
        held = self.held.get(zone)
        moved = committed_since(session, None if held is None else held.mark)
        if moved is None:
            return derive_scores(session, now, zone)
        if held is not None and not moved and held.serves(day, now):
            return held.scores
        with self.guard:
            derivation = self.boarding.get((zone, day))
            leads = derivation is None
            if derivation is None:
                derivation = self.boarding[(zone, day)] = Derivation()
            deriving = self.deriving.setdefault(zone, threading.Lock())
        if leads:
            with deriving:
                with self.guard:
                    del self.boarding[(zone, day)]
                self.lead(derivation, session.get_bind().engine.url, now, zone, day)
        return derivation.scores()

    def lead(self, derivation: Derivation, url: URL, now: dt.datetime, zone: str, day: dt.date) -> None:
        """Derive for every reader aboard, or hand them the held derivation where nothing committed while they waited."""
        try:
            with Session(bind=unpooled_engine(url), autoflush=False) as own:
                held = self.held.get(zone)
                if held is None or not held.serves(day, now) or committed_since(own, held.mark) is not False:
                    held = HeldScores(mark_trail(own), day, now, derive_scores(own, now, zone))
                    self.held[zone] = held
                    logger.info(
                        'scores_derived',
                        zone=zone,
                        records=len(held.scores.by_number),
                        watermark=held.mark.watermark,
                        trail_rows=held.mark.rows,
                    )
            derivation.held = held
        except BaseException as error:
            derivation.error = error
            raise
        finally:
            derivation.ended.set()


SCORES = ScoresMemo()


def score_all(session: Session, now: dt.datetime, zone: str) -> Scores:
    """Every open record's scoring at `now`, held from an earlier read where no write has committed since, as `ScoresMemo` says."""
    return SCORES.scores(session, now, zone)


def no_scores() -> Scores:
    """The scores of a read whose selection holds none: no record is scored, so each standing keeps only its placed score."""
    return Scores(ScoreInputs(DEFAULTS, {}, None, {}, {}, {}, {}, None), {})


def scores_if(needed: Collection[read_derivations.Derivation], session: Session, now: dt.datetime, zone: str) -> Scores:
    """`score_all`, where `needed` holds the score, else `no_scores`."""
    return score_all(session, now, zone) if read_derivations.Derivation.SCORE in needed else no_scores()


def pursuit_focus_factor(factors: Mapping[int, float] | None, pursuit: int) -> float:
    """One pursuit's factor among `factors`, as `record_focus_factor` reads a record reaching only that pursuit."""
    if factors is None:
        return NO_FOCUS_FACTOR
    return factors.get(pursuit, NO_PURSUIT_FACTOR)


# --- reading one record's score, and placing every slot


def record_note(record: OpenRecord, scored: Scored | None, unit: str) -> str:
    if scored is None and record.benefit is not None and record.benefit_unit != unit:
        return f'unscored: its benefit counts in {record.benefit_unit}, and the weights in force count in {unit}'
    if scored is None:
        return 'unscored: no benefit judged yet'
    if scored.band == 'no_benefit':
        return f'no benefit: {record.reason}'
    return cost_note(scored.cost, record.kind)


def own_benefit_and_cost(scoring: RecordScoring) -> schemas.OwnBenefitAndCost:
    """The record's own benefit and cost, which `slate show` and every list serve alike."""
    own = scoring.own
    return schemas.OwnBenefitAndCost(
        benefit_per_week=scoring.record.benefit,
        benefit_unit=scoring.record.benefit_unit,
        cost=None if own is None else own.cost.amount,
        cost_basis=None if own is None else own.cost.basis,
    )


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
        **dict(own_benefit_and_cost(scoring)),
        benefit_reason=record.reason,
        unit=weights.unit,
        score=None if scored is None else scored.value,
        effective_score=scoring.effective,
        effective_band=scoring.effective_band,
        inherited_from=scoring.inherited_from,
        band='unscored' if scored is None else scored.band,
        rate=None if scored is None else scored.rate,
        spent=scoring.spent,
        factors=factors,
        placed_score=record.placed_score,
        placed_ts=record.placed_ts,
        note=record_note(record, scored, weights.unit),
    )


def effective_band(scores: Scores, number: int) -> Band:
    """The band of a record's effective score, and `unscored` for a closed or shelved record, which has none."""
    scoring = scores.of(number)
    return 'unscored' if scoring is None else scoring.effective_band


def score_standing(scores: Scores, number: int, placed_score: float | None) -> schemas.ScoreStanding:
    """The score fields a record's read carries. A closed or shelved record keeps its placed score and has no effective one."""
    scoring = scores.of(number)
    if scoring is None:
        return schemas.ScoreStanding(placed_score=placed_score)
    return schemas.ScoreStanding(
        **dict(own_benefit_and_cost(scoring)),
        placed_score=placed_score,
        effective_score=scoring.effective,
        effective_band=scoring.effective_band,
        score_inherited_from=scoring.inherited_from,
        cost_unit=scores.inputs.weights.unit,
    )


@dataclass(frozen=True)
class Placement:
    number: int
    placed_from: float | None
    placed_at: float | None


def place(session: Session, scores: Scores, now: dt.datetime, numbers: Collection[int] | None = None) -> list[Placement]:
    """Write `placed_score` on each open record that `score_all` says moves. An upkeep finish alone calls it.

    A record in a slot of its own moves once its effective score moves past the replace threshold, or
    as it leaves its initiative's slot. An issue inside its initiative's slot moves with that slot.
    """
    threshold = scores.inputs.weights.score.replace_threshold
    moved = [
        Placement(number, scoring.record.placed_score, scoring.placing_at)
        for number, scoring in sorted(scores.by_number.items())
        if (numbers is None or number in numbers) and scoring.moves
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
