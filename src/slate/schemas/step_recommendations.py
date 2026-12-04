"""What each planning step caught against its cost, and whether history would run it, printed beside the rule that decides."""

import datetime as dt
from typing import Annotated
from typing import Literal

from pydantic import ConfigDict
from pydantic import Field
from pydantic import NonNegativeInt

from slate.models.worklog import ReviewedStep
from slate.schemas.record import RecordModel
from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written

StepArm = Literal['run', 'skip']
PlanningDepth = Literal['one_shot', 'plan', 'design']


class StepOutcomeWrite(WireModel):
    """How many of the review's points were accepted, changed and rejected. A later write replaces them."""

    model_config = ConfigDict(extra='forbid')

    accepted: NonNegativeInt
    changed: NonNegativeInt
    rejected: NonNegativeInt


class StepOutcome(RecordModel):
    initiative_number: int
    step: ReviewedStep
    accepted: int
    changed: int
    rejected: int
    caught: Annotated[int, Field(description='Accepted plus changed')]
    recorded_ts: dt.datetime
    recorded_by: str


class StepOutcomeWritten(Written):
    outcome: StepOutcome


class RuleInForce(WireModel):
    """The rule that decides which steps run, as the deployment's `SLATE_STEP_RULE` states it. A recommendation changes nothing."""

    statement: Annotated[str | None, Field(description='Null where the deployment names no rule')]


class StepHistory(WireModel):
    """The outcomes of the same step on the initiatives nearest this one, which the recommendation draws on."""

    outcomes: Annotated[int, Field(description='Outcomes of the step with a recorded cost, on initiatives other than this one')]
    like_numbers: Annotated[list[int], Field(description='The initiatives behind it, nearest first')]
    caught: int
    cost: float


class StepRecommendation(WireModel):
    step: ReviewedStep
    recommendation: Annotated[StepArm | None, Field(description='What history would do; null where it is too thin to say')]
    note: str
    expected_catch: float | None
    expected_cost: float | None
    catch_per_cost: Annotated[float | None, Field(description='The posterior mean of the points it catches per unit of cost')]
    baseline_catch_per_cost: Annotated[float | None, Field(description="Every step's points caught over their cost, pooled")]
    probability_run_beats_baseline: Annotated[
        float | None, Field(description='The posterior probability that running it catches more per unit of cost than the baseline')
    ]
    history: StepHistory
    planned: Annotated[bool, Field(description='Whether this initiative plans the step, which the rule reads')]
    outcome: Annotated[StepOutcome | None, Field(description="This initiative's own outcome at the step, where recorded")]
    cost: Annotated[float | None, Field(description="What this initiative's worklogs at the step spent; null where none reported")]


class InitiativeStepRecommendations(WireModel):
    number: int
    title: str
    unit: str
    issues: Annotated[int, Field(description='Its issues, less those canceled, which size it')]
    repos: Annotated[int, Field(description='The repos its issues name')]
    bandit: Annotated[
        Literal['majority_thompson_arm_over_nearest_outcomes'],
        Field(description='The arm that Thompson sampling over the nearest outcomes plays more often, read without a draw'),
    ]
    rule: RuleInForce
    rule_decides: Annotated[bool, Field(description='Always true: the rule decides, and the recommendation is printed beside it')]
    steps: list[StepRecommendation]


class DepthHistory(WireModel):
    """The completed issues nearest this one that were taken at one depth, and what they cost."""

    depth: PlanningDepth
    issues: int
    like_numbers: list[int]
    cost_p50: Annotated[float | None, Field(description='The median cost of those with a recorded cost')]


class IssueSteps(WireModel):
    number: int
    title: str
    status: str
    depth: Annotated[PlanningDepth, Field(description='Read from the documents it holds: a design, a plan, or neither for one shot')]
    documents: Annotated[list[str], Field(description='The names of the documents it holds')]
    recommendation: Annotated[PlanningDepth | None, Field(description='Null while no catch is recorded for an issue')]
    note: str
    unit: str
    history: list[DepthHistory]
    rule: RuleInForce
    rule_decides: bool
