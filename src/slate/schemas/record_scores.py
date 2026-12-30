"""A record's judged benefit, its cost estimates, and the score that benefit over cost, focus and age give it.

`services/record_scores.py` derives every score on read, and `docs/weights.md` says what each
factor and band means.
"""

import datetime as dt
from typing import Annotated
from typing import Literal
from typing import get_args

from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

from slate.models.worklog import StepName
from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written

# How soon the work pays back its cost, from its payback rate, fastest first. Views name, color and
# roll up rows by band, and `GET /issues?band=` keeps one. The order reads the placed score, never a band.
Band = Literal['week', 'month', 'quarter', 'longer', 'no_benefit', 'unscored']
BANDS: tuple[Band, ...] = get_args(Band)
BAND_FILTER = f"The band of the issue's effective score: {', '.join(BANDS)}. A closed issue reads unscored"
# Where a score's cost came from, one per edge case of the bands' decision table.
CostBasis = Literal['estimate', 'median_of_open', 'median_of_all_open', 'no_estimate', 'past_median']
FactorName = Literal['delay_cost_over_cost', 'focus', 'age']


class BenefitJudgment(WireModel):
    """What having the work done is worth per week, in the cost unit of the weights in force, and why."""

    model_config = ConfigDict(extra='forbid')

    benefit_per_week: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    benefit_reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class BenefitWritten(Written):
    """The judgment as stored. `benefit_unit` is the cost unit in force when it was judged."""

    number: int
    benefit_per_week: float
    benefit_reason: str
    benefit_unit: str


class ScoreFactor(WireModel):
    """One factor of a score: its log2 value, its weight, and their product, as Slurm's `sprio` prints each."""

    name: FactorName
    value: float
    weight: float
    weighted: float


class OwnBenefitAndCost(WireModel):
    """The record's own judged benefit, and the cost that its own score divides that benefit by.

    `benefit_unit` names the unit of the judged benefit. `cost` is what is left to spend in the
    unit in force, and `cost_basis` says which edge case set it. Where `benefit_unit` differs from
    the unit in force, the record is unscored until it is judged again, so `cost` and `cost_basis`
    read null. They read null too while no benefit is judged.
    """

    benefit_per_week: float | None = None
    benefit_unit: str | None = None
    cost: float | None = None
    cost_basis: CostBasis | None = None


class RecordScore(OwnBenefitAndCost):
    """A record's score and how it was reached.

    `score` is the record's own: the weighted sum of `factors`, null while no benefit is judged.
    `band` is the band of that own score. `effective_score` is where the order would place it: its
    own, else the slot's that holds it, raised to the most valuable score among what waits on it.
    `effective_band` is the band of that score. `inherited_from` names the record whose score it
    took, where that is not its own. `unit` is the unit in force, which `cost` counts in.
    `note` is the line `slate show` prints.
    """

    benefit_reason: str | None
    unit: str
    score: float | None
    effective_score: float | None
    effective_band: Band
    inherited_from: int | None
    band: Band
    rate: float | None
    spent: float
    factors: list[ScoreFactor]
    placed_score: float | None
    placed_ts: dt.datetime | None
    note: str


class ScoreStanding(OwnBenefitAndCost):
    """Where the score places a record now, carried on its read for the views that name and color it by band.

    `placed_score` is the record's own placed score, which an upkeep finish writes, and the queue
    sorts its slot by it. `effective_score` and `effective_band` are its effective score now and that
    score's band, as `GET /records/{number}` reads them. `score_inherited_from` names the record
    whose score it took, where that is not its own. The benefit and the cost are the record's own,
    as `RecordScore` serves them. `cost` counts in `cost_unit`, the unit in force. Where
    `score_inherited_from` is set, the order ranks the record by that record's score, so its own
    benefit and cost can read null. A closed or shelved record keeps its `placed_score`, and reads
    `unscored` and null for the rest.
    """

    placed_score: float | None = None
    effective_score: float | None = None
    effective_band: Band = 'unscored'
    score_inherited_from: int | None = None
    cost_unit: str | None = None


class KindEstimate(WireModel):
    """One kind's percentiles over the whole life of each record like it, and over each one's largest single session.

    The size gate prices the compactions' session percentiles. They are null on an initiative's
    summed estimate, and on an estimate written before slate recorded them.
    """

    kind: str
    p10: float
    p50: float
    p90: float
    records_with_it: int
    session_p10: float | None = None
    session_p50: float | None = None
    session_p90: float | None = None


class Estimate(WireModel):
    """One estimate: p10, p50 and p90 per declared kind, and of the weighted cost in `unit`.

    `too_little_history` is true under five records like it, and then every percentile is null and
    `kinds` is empty. `step` is the step whose worklog opening on an initiative wrote it, and null
    for any other estimate. `summed_issues` names the issues whose estimates it adds, kind by kind,
    to an estimate of the initiative's own steps. That part is drawn from `like_numbers`, each
    counting only what its own worklogs spent. `summed_issues` is null where the estimate was drawn
    whole from `like_numbers`. `compactions_session_p50_of_halves` is each half of an issue's
    largest-session p50 compactions, which the size gate prices against the whole, and null where
    the estimate counts no compactions. `history_records_with_compactions` counts the records whose
    work held a compaction in the history it drew on, and is null where none had reported one.
    `params_id` is the fitted set of constants that drew `like_numbers`, as `slate estimate-params
    list` lists them, and null for the code's constants.
    """

    id: int
    first: bool
    estimated_ts: dt.datetime
    record_kind: str
    step: StepName | None
    unit: str
    weights_id: int | None
    params_id: int | None = None
    records_like_it: int
    like_numbers: list[int]
    summed_issues: list[int] | None
    too_little_history: bool
    cost_p10: float | None
    cost_p50: float | None
    cost_p90: float | None
    kinds: list[KindEstimate]
    compactions_session_p50_of_halves: list[float] | None = None
    history_records_with_compactions: int | None = None


class RecordEstimates(WireModel):
    """A record's first estimate, which stays, and its latest, which a score reads. One estimate is both.

    `series` is every estimate, oldest first, so a reader sees what each step's estimate said.
    """

    first: Estimate
    latest: Estimate
    count: int
    series: list[Estimate]
