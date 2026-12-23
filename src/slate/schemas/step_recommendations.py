"""What each planning step's review caught on initiatives like this one, printed beside the rule that decides."""

import datetime as dt
from typing import Annotated
from typing import Literal

from pydantic import ConfigDict
from pydantic import Field
from pydantic import NonNegativeInt
from pydantic.config import JsonDict

from slate.models.worklog import ReviewedStep
from slate.schemas.record import RecordModel
from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written

StepArm = Literal['run', 'skip']
PlanningDepth = Literal['one_shot', 'plan', 'design']
# Only an older client reads a verdict's field, and oasdiff lets the document drop each from this day.
VERDICT_SUNSET: JsonDict = {
    'x-sunset': '2027-01-05',
    'x-deprecated-reason': "slate gives no run-or-skip verdict. Read the step's history and note.",
}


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
    """The rule that decides which steps run, as the deployment's `SLATE_STEP_RULE` states it. History changes nothing."""

    statement: Annotated[str | None, Field(description='Null where the deployment names no rule')]


class StepHistory(WireModel):
    """The outcomes of the same step on the initiatives nearest this one, which the note counts."""

    outcomes: Annotated[int, Field(description='Outcomes of the step on initiatives other than this one')]
    like_numbers: Annotated[list[int], Field(description='The initiatives behind it, nearest first')]
    caught: Annotated[int, Field(description='The points kept, accepted or changed, over those outcomes')]
    rejected: Annotated[int, Field(description='The points rejected over those outcomes')]
    cost: Annotated[float, Field(description="What those initiatives' worklogs at the whole step spent, of those that reported a cost")]


class StepRecommendation(WireModel):
    step: ReviewedStep
    recommendation: Annotated[StepArm | None, Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always null')] = None
    note: Annotated[str, Field(description="What the history says of the step's review, in words, or why it says nothing")]
    expected_catch: Annotated[float | None, Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always null')] = None
    expected_cost: Annotated[float | None, Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always null')] = None
    catch_per_cost: Annotated[float | None, Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always null')] = None
    baseline_catch_per_cost: Annotated[
        float | None, Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always null')
    ] = None
    probability_run_beats_baseline: Annotated[
        float | None, Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always null')
    ] = None
    history: StepHistory
    planned: Annotated[bool, Field(description='Whether this initiative plans the step, which the rule reads')]
    outcome: Annotated[StepOutcome | None, Field(description="This initiative's own outcome at the step, where recorded")]
    cost: Annotated[float | None, Field(description="What this initiative's worklogs at the whole step spent; null where none reported")]


class InitiativeStepRecommendations(WireModel):
    number: int
    title: str
    unit: str
    issues: Annotated[int, Field(description='Its issues, less those canceled, which size it')]
    repos: Annotated[int, Field(description='The repos its issues name')]
    bandit: Annotated[
        Literal['majority_thompson_arm_over_nearest_outcomes'],
        Field(deprecated=True, json_schema_extra=VERDICT_SUNSET, description='Always this value, though no bandit is read'),
    ] = 'majority_thompson_arm_over_nearest_outcomes'
    rule: RuleInForce
    rule_decides: Annotated[bool, Field(description='Always true: the rule decides, and history is printed beside it')]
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
