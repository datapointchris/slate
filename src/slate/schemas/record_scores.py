"""A record's judged benefit, its cost estimates, and the score that benefit over cost, focus and age give it.

`services/record_scores.py` derives every score on read, and `docs/weights.md` says what each
factor and band means.
"""

import datetime as dt
from typing import Annotated
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

from slate.schemas.write_effects import Written

# How soon the work pays back its cost, from its payback rate. Views print a band; nothing sorts or filters on one.
Band = Literal['week', 'month', 'quarter', 'longer', 'no_benefit', 'unscored']
# Where a score's cost came from, one per edge case of the bands' decision table.
CostBasis = Literal['estimate', 'median_of_open', 'median_of_all_open', 'no_estimate', 'past_median']
FactorName = Literal['delay_cost_over_cost', 'focus', 'age']


class BenefitJudgment(BaseModel):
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


class ScoreFactor(BaseModel):
    """One factor of a score: its log2 value, its weight, and their product, as Slurm's `sprio` prints each."""

    name: FactorName
    value: float
    weight: float
    weighted: float


class RecordScore(BaseModel):
    """A record's score and how it was reached.

    `score` is the record's own: the weighted sum of `factors`, null while no benefit is judged.
    `effective_score` is where the order would place it: its own, else the slot's that holds it,
    raised to the most valuable score among what waits on it. `inherited_from` names the record
    whose score it took, where that is not its own. `cost` is in `unit`, and `cost_basis` says which
    edge case set it. `benefit_unit` is the unit the benefit was judged in. Where it differs from
    `unit`, the record is unscored until it is judged again. `note` is the line `slate show` prints.
    """

    benefit_per_week: float | None
    benefit_reason: str | None
    benefit_unit: str | None
    unit: str
    score: float | None
    effective_score: float | None
    inherited_from: int | None
    band: Band
    rate: float | None
    cost: float | None
    cost_basis: CostBasis | None
    spent: float
    factors: list[ScoreFactor]
    placed_score: float | None
    placed_ts: dt.datetime | None
    note: str


class KindEstimate(BaseModel):
    kind: str
    p10: float
    p50: float
    p90: float
    records_with_it: int


class Estimate(BaseModel):
    """One estimate: p10, p50 and p90 per declared kind, and of the weighted cost in `unit`.

    `too_little_history` is true under five records like it, and then every percentile is null and
    `kinds` is empty.
    """

    id: int
    first: bool
    estimated_ts: dt.datetime
    record_kind: str
    unit: str
    weights_id: int | None
    records_like_it: int
    like_numbers: list[int]
    too_little_history: bool
    cost_p10: float | None
    cost_p50: float | None
    cost_p90: float | None
    kinds: list[KindEstimate]


class RecordEstimates(BaseModel):
    """A record's first estimate, which stays, and its latest, which a score reads. One estimate is both."""

    first: Estimate
    latest: Estimate
    count: int
