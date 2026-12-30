import datetime as dt
from typing import Annotated
from typing import Any
from uuid import UUID

from pydantic import AfterValidator
from pydantic import ConfigDict
from pydantic import model_validator

from slate.models.initiative import ALWAYS_PLANNED_STEPS
from slate.models.worklog import StepName
from slate.schemas.claim import Claim
from slate.schemas.not_null import NotNull
from slate.schemas.pursuit import InPursuits
from slate.schemas.record import Actor
from slate.schemas.record import RecordModel
from slate.schemas.record import RecordSummary
from slate.schemas.record import SummaryText
from slate.schemas.record_check import CheckRequest
from slate.schemas.record_check import LastCheck
from slate.schemas.record_parts import RecordParts
from slate.schemas.record_ref import RecordRef
from slate.schemas.record_ref import RefText
from slate.schemas.record_scores import ScoreStanding
from slate.schemas.worklog import CheckedStep
from slate.schemas.worklog import RecordStage
from slate.schemas.write_effects import Written

# An initiative answers to its UUID, its number or its name, and the API resolves each.
InitiativeRef = UUID | int | str


def refuse_always_planned(step: StepName) -> StepName:
    if step in ALWAYS_PLANNED_STEPS:
        raise ValueError(f'{step} is always planned, because {ALWAYS_PLANNED_STEPS[step]}')
    return step


NotPlannedStep = Annotated[StepName, AfterValidator(refuse_always_planned)]


class InitiativeSummary(RecordModel):
    id: UUID
    number: int
    name: str
    status: str
    autofix: bool


class InitiativeWrite(RecordModel):
    """A create or an edit. A field it does not name is refused rather than dropped, so a client sending one learns it was not applied.

    `position` is refused by name, so a client sending it learns what places an initiative now.
    """

    model_config = ConfigDict(from_attributes=True, extra='forbid')

    @model_validator(mode='before')
    @classmethod
    def refuse_position(cls, data: Any) -> Any:
        if isinstance(data, dict) and 'position' in data:
            raise ValueError(
                'position is not a field: an initiative is placed in the queue by its placed score, '
                'which `slate initiatives edit --benefit-per-week` judges, or ahead of every score by a pin'
            )
        return data


class InitiativeCreate(InitiativeWrite):
    """`refs` are linked as the caller, each once."""

    name: str
    summary: SummaryText
    description: str | None = None
    status: str = 'active'
    status_reason: str | None = None
    autofix: bool = False
    tags: list[str] = []
    pursuits: list[int] = []
    not_planned_steps: list[NotPlannedStep] = []
    refs: list[RefText] = []


class InitiativeUpdate(InitiativeWrite):
    """`closed_ts` is stamped on the move into a terminal status and cleared on reopen.

    `tags`, `pursuits` and `not_planned_steps` each replace the whole set.
    """

    name: NotNull[str] = None
    summary: NotNull[SummaryText] = None
    description: str | None = None
    status: NotNull[str] = None
    status_reason: str | None = None
    autofix: NotNull[bool] = None
    tags: NotNull[list[str]] = None
    pursuits: NotNull[list[int]] = None
    not_planned_steps: NotNull[list[NotPlannedStep]] = None


class InitiativeSteps(RecordModel):
    """The steps of an initiative's life, which its read and its board row both carry, derived on every read.

    `steps` is each step checked on it, in position order, and `stage` the furthest of them, or
    `idea` before any. `not_planned_steps` is each step it will not run, in position order, which
    the queue never offers.
    """

    steps: list[CheckedStep] = []
    stage: RecordStage = 'idea'
    not_planned_steps: list[StepName] = []


class Initiative(InPursuits, InitiativeSteps, ScoreStanding):
    """An initiative and the counts that say whether work is left in it.

    The three counts partition `issue_count`. `repos` is derived from every issue
    not canceled, never stored, so it cannot drift from what the work touches.
    `claim` is the initiative's unended claim, live or expired. Its placed score places it, with its
    issues, in the queue. `depends_on` is each initiative or
    issue it waits on, and `waiting_initiatives` each initiative waiting on it,
    open or closed, by number. `tags` is the
    initiative's own, and each of its issues reads them as its own too. `pursuits` is each
    pursuit it is in, in number order, and each of its issues reads them as its own. `flow_id` is
    the flow of the work that created it, or of the idea promoted into it. `last_check` is its
    latest check, and `check_request` someone asking that it be checked next, each null where there
    is none. `refs` is each key or URL that the initiative names as what it came from, oldest first.
    `is_ready` says whether it can be taken now: it is active, no live claim holds it, and no open
    record it waits on holds its start, as `services/issue_readiness.py` derives it.
    """

    id: UUID
    number: int
    name: str
    summary: str
    description: str | None = None
    status: str
    status_reason: str | None = None
    rank: float
    pinned_ts: dt.datetime | None = None
    pinned_by: str | None = None
    pinned_session: str | None = None
    flow_id: str | None = None
    autofix: bool
    created_ts: dt.datetime
    closed_ts: dt.datetime | None = None
    tags: list[str] = []
    refs: list[RecordRef] = []
    issue_count: int = 0
    open_count: int = 0
    completed_count: int = 0
    canceled_count: int = 0
    repos: list[str] = []
    claim: Claim | None = None
    last_check: LastCheck | None = None
    check_request: CheckRequest | None = None
    depends_on: list[RecordSummary] = []
    waiting_initiatives: list[RecordSummary] = []
    is_ready: bool = False


class InitiativeDetail(Initiative, RecordParts):
    """An initiative with its claims, comments and documents."""


class InitiativeWritten(Written):
    initiative: Initiative


class InitiativeFold(RecordModel):
    """A fold: the initiative `into` names takes this one's issues, documents, artifacts and every row on its number.

    `holder` names whose claim on the folded initiative moves to the target, as an idea's fold
    names it. Left out, it is the caller's actor.
    """

    model_config = ConfigDict(from_attributes=True, extra='forbid')

    into: InitiativeRef
    holder: Actor | None = None
