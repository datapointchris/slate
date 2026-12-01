"""A worklog's read, and the requests that start, join, finish, link and edit one."""

import datetime as dt
from typing import Annotated
from typing import Literal

from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

from slate.models.worklog import LinkKindName
from slate.models.worklog import StepName
from slate.models.worklog import WorklogStage
from slate.schemas.claim import Claim
from slate.schemas.claim import ClaimWait
from slate.schemas.document import DocumentVersionRef
from slate.schemas.record import Actor
from slate.schemas.record import RecordModel
from slate.schemas.record import RecordRef
from slate.schemas.record import RecordSummary
from slate.schemas.tokens import AmountsByKind
from slate.schemas.tokens import TokenEstimate
from slate.schemas.tokens import TokensByKind
from slate.schemas.write_effects import Written

# The same three a claim reads as. `live` is under way. `expired` is under a claim that ran out,
# which no write has ended yet. `ended` is history.
WorklogState = Literal['live', 'expired', 'ended']

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# The furthest step checked on a record, or `idea` before any.
RecordStage = Literal['idea'] | StepName


class WorklogStep(RecordModel):
    """One step of a record's life, at its `position` in the order a record goes through them."""

    name: str
    description: str
    position: int


class CheckedStep(RecordModel):
    """A step checked on a record, read from the latest worklog of that step whose ending performed it.

    `session` is the first agent session that worked in that worklog, null where none did.
    """

    step: StepName
    worklog: str
    ended_ts: dt.datetime
    session: str | None = None


class WorklogSpan(RecordModel):
    """One session's time in the worklog, and the tokens it spent there.

    `ended_ts` is null while the session is still in it. `amounts` is each kind it spent there, and
    `tokens` the token kinds among them. Both are null while no moment the session reported landed in it.
    """

    session: str
    directory: str | None = None
    started_ts: dt.datetime
    ended_ts: dt.datetime | None = None
    tokens: TokensByKind | None = None
    amounts: AmountsByKind | None = None


class WorklogLink(RecordModel):
    kind: str
    ref: str
    repo: str | None = None
    session: str | None = None
    linked_ts: dt.datetime
    linked_by: str


class Worklog(RecordModel):
    """One go at one record, named `<record>.<sequence>`.

    `state`, `stage`, `held_until` and `tokens` are derived on every read. `held_until` is when it
    stopped being under way: its end, else where its claim ran out or ended, and null while live.
    `claim` is the claim it is worked under, and `waits` every stretch that claim's holder began
    waiting while the claim was on it. `follows` names the worklog that `claims advance` or
    `claims adopt` ended to open it, null where none did. `amounts` sums its spans', as each
    session last reported them, and is null while none of its spans holds a reported moment.
    `tokens` is the token kinds among them.
    `document_versions` is every version a session wrote while in it, oldest first. `step` is the
    step of its record's life it performed, null where it names none. `estimate` is the tokens by
    kind its record's work is expected to spend, null where no kind is estimated. `flow_id` is its
    record's flow, whatever flow the session that opened it worked under. `former_names` is each
    name it held before a fold moved it to another record, oldest first, and each still reads it.
    """

    name: str
    former_names: list[str] = []
    record_number: int
    sequence: int
    record: RecordSummary
    opened_by: str
    step: str | None = None
    follows: str | None = None
    estimate: TokenEstimate | None = None
    started_ts: dt.datetime
    ended_ts: dt.datetime | None = None
    outcome: str | None = None
    ended_by: str | None = None
    flow_id: str | None = None
    held_until: dt.datetime | None = None
    state: WorklogState
    stage: WorklogStage
    claim: Claim | None = None
    waits: list[ClaimWait] = []
    tokens: TokensByKind | None = None
    amounts: AmountsByKind | None = None
    spans: list[WorklogSpan] = []
    links: list[WorklogLink] = []
    document_versions: list[DocumentVersionRef] = []


class WorklogStart(RecordModel):
    """Open a worklog with no hold. `session` joins it, leaves any other worklog it was in, and takes the record's claim it holds.

    A field it does not name is refused rather than dropped, so a client sending one learns it was not applied.
    """

    model_config = ConfigDict(from_attributes=True, extra='forbid')

    record: RecordRef
    opened_by: Actor
    step: StepName | None = None
    session: NonBlank | None = None
    host: str | None = None
    directory: str | None = None


class WorklogJoin(RecordModel):
    session: NonBlank
    host: str | None = None
    directory: str | None = None


class WorklogFinish(RecordModel):
    finished_by: Actor


class WorklogLinkAdd(RecordModel):
    kind: LinkKindName
    ref: Annotated[NonBlank, Field(description="A commit's sha, or a pull request's URL")]
    repo: str | None = None
    session: NonBlank | None = None
    linked_by: Actor


class WorklogUpdate(RecordModel):
    """`step: null` clears it. A field it does not name is refused, as `WorklogStart` refuses one.

    `estimate` sets each kind it names and keeps the rest, so one kind is set alone. A kind named
    null clears that kind, and `estimate: null` clears every kind.
    """

    model_config = ConfigDict(from_attributes=True, extra='forbid')

    step: StepName | None = None
    estimate: TokenEstimate | None = None


class WorklogWritten(Written):
    worklog: Worklog
