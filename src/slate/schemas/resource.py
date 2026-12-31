"""Every record and worklog as the fleet's resource, which a request asking for `application/vnd.fleet.resource+json` gets.

The envelope is `fleet_library_copies/resource-shape-schema.json`'s. `spec` holds what the record's
author set, `status` what slate derives or observes, and `metadata` its times, owners, relations
and identifiers. Each key of a kind's default answer lands at one path here, mostly under its own
name. `docs/records.md` § "Under the resource media type, every record answers as a resource"
names the keys that move.

A kind's `ListedResource` is what a list answers: the fields that its default list carries, plus
its conditions. A kind's `Resource` is what a read by number answers, and what a write answers where
its default answer carries the record whole. `score`, `estimate`, `changes`, `issues`,
`initiatives` and `children` are read only by a read of one record, and are null in a write.
An issue list carries `estimate` too, on each row that has one, where its `fields` selected it.
"""

import datetime as dt
from typing import Annotated
from typing import Any
from typing import Literal
from typing import get_args
from uuid import UUID

from pydantic import ConfigDict
from pydantic import Field
from pydantic import RootModel
from pydantic import WithJsonSchema
from pydantic.json_schema import SkipJsonSchema

from slate.models.worklog import StepName
from slate.models.worklog import WorklogStage
from slate.schemas.artifact import ArtifactSummary
from slate.schemas.claim import Claim
from slate.schemas.claim import ClaimWait
from slate.schemas.comment import Comment
from slate.schemas.document import DocumentSummary
from slate.schemas.document import DocumentVersionRef
from slate.schemas.footprint import FootprintMember
from slate.schemas.idea import Became
from slate.schemas.idea import Idea
from slate.schemas.idea import IdeaSize
from slate.schemas.initiative import InitiativeSummary
from slate.schemas.initiative_progress import BurnupStep
from slate.schemas.initiative_progress import IssueStateCounts
from slate.schemas.issue import Blocker
from slate.schemas.issue import IssueDependencySummary
from slate.schemas.issue import IssueSummary
from slate.schemas.issue import Landing
from slate.schemas.pursuit import PursuitRoadmap
from slate.schemas.pursuit import PursuitSummary
from slate.schemas.queue import RecordQueueRow
from slate.schemas.record import RecordSummary
from slate.schemas.record_change import RecordChange
from slate.schemas.record_check import CheckRequest
from slate.schemas.record_check import LastCheck
from slate.schemas.record_parts import RedirectedFrom
from slate.schemas.record_read import RecordBatchFailure
from slate.schemas.record_ref import RecordRef
from slate.schemas.record_scores import Band
from slate.schemas.record_scores import RecordEstimates
from slate.schemas.record_scores import ScoreFactor
from slate.schemas.record_scores import ScoreStanding
from slate.schemas.resource_condition_types import ConditionType
from slate.schemas.tokens import AmountsByKind
from slate.schemas.wire_model import WireModel
from slate.schemas.work_totals import WorkTotals
from slate.schemas.worklog import CheckedStep
from slate.schemas.worklog import RecordStage
from slate.schemas.worklog import WorklogLink
from slate.schemas.worklog import WorklogSpan
from slate.schemas.worklog import WorklogState
from slate.schemas.write_effects import Written

RESOURCE_SCHEMA_VERSION: Literal[1] = 1

# `<service>/<collection>/<id>`, as resource-shape-schema.json's `name` reads it.
ResourceName = Annotated[str, Field(pattern=r'^[a-z][a-z0-9-]*(/([A-Za-z0-9._~-]|%[0-9A-F]{2})+){2,}$')]


class ShapeModel(WireModel):
    """A part of the envelope whose absent keys the shape leaves out rather than null.

    resource-shape-schema.json types a condition's `message` and metadata's times as strings, so an
    absent one is left out of the answer. A client decodes such a key as an optional pointer.
    """

    model_config = ConfigDict(json_schema_serialization_defaults_required=False, validate_by_name=True, validate_by_alias=True)


def is_absent(value: object) -> bool:
    return value is None


def absent_unless_set(alias: str | None = None) -> Any:
    """A key left out of the answer while it holds nothing."""
    return Field(None, alias=alias, exclude_if=is_absent)


# The library adds types, so the wire carries an open string while slate builds only the ones it knows.
OpenConditionType = Annotated[
    ConditionType,
    WithJsonSchema(
        {
            'type': 'string',
            'description': (
                'One of the types that resource-condition-types-schema.json defines, which owns the set and adds to it. '
                'A reader keeps a type it does not know. The known types: ' + ', '.join(get_args(ConditionType)) + '.'
            ),
        }
    ),
]


class Condition(ShapeModel):
    """One condition, derived on every read. `reason` is one of the reasons resource-condition-types-schema.json lists for `type`."""

    type: OpenConditionType
    status: Literal['True', 'False', 'Unknown']
    reason: str
    message: str | SkipJsonSchema[None] = absent_unless_set()


class Relation(WireModel):
    """Another resource this one points at, and how, such as `DiscoveredFrom`."""

    type: Annotated[str, Field(pattern=r'^[A-Z][A-Za-z0-9]*$')]
    name: ResourceName


class ResourceIdentifiers(ShapeModel):
    """Each identity of the resource that another store joins on, under identifiers-shared-across-stores-schema.json's names."""

    slate_record: int | SkipJsonSchema[None] = absent_unless_set('slate-record')
    slate_worklog: str | SkipJsonSchema[None] = absent_unless_set('slate-worklog')
    flow: str | SkipJsonSchema[None] = absent_unless_set()
    repo: str | SkipJsonSchema[None] = absent_unless_set()


class ResourceMetadata(ShapeModel):
    """When the resource was created and last changed, what it belongs to and points at, and its identifiers."""

    created: dt.datetime | SkipJsonSchema[None] = absent_unless_set()
    updated: dt.datetime | SkipJsonSchema[None] = absent_unless_set()
    owners: list[ResourceName]
    relations: list[Relation]
    identifiers: ResourceIdentifiers


class ResourceEnvelope(WireModel):
    schema_version: Literal[1] = RESOURCE_SCHEMA_VERSION
    name: ResourceName
    metadata: ResourceMetadata


class RecordChangesRead(WireModel):
    """A record's latest changes, newest first, as many as `?changes=` asked for. `older` says whether more exist."""

    rows: list[RecordChange]
    older: bool


class RecordPartsStatus(WireModel):
    """What a read of one record carries beside its kind's own fields, as `RecordParts` names it."""

    claims: list[Claim]
    comments: list[Comment]
    documents: list[DocumentSummary]
    artifacts: list[ArtifactSummary]
    redirected_from: list[RedirectedFrom]


class ReadOfOneRecord(RecordPartsStatus):
    """What only a read of one record composes, each null where the answer read none.

    `changes` is set where the read asked for `?changes=`. `children` names each pull request the
    record's worklogs linked, as `github/<owner>/<repo>/pulls/<n>`. `asked_as` is the retired number
    that the read followed to the record, and a cut answer keeps it wherever it is set.
    """

    changes: RecordChangesRead | None = None
    children: list[ResourceName] | None = None
    asked_as: int | None = None


class ReadScore(WireModel):
    """How a read of one record reached its score, beside the score keys that its status carries flat.

    `RecordScore`'s other keys are the status's own `benefit_per_week`, `benefit_unit`, `cost`,
    `cost_basis`, `effective_score`, `effective_band`, `placed_score` and `score_inherited_from`, so
    each fact has one path in the resource.
    """

    benefit_reason: str | None
    unit: str
    score: float | None
    band: Band
    rate: float | None
    spent: float
    factors: list[ScoreFactor]
    placed_ts: dt.datetime | None
    note: str


class ScoredReadOfOneRecord(ReadOfOneRecord):
    score: ReadScore | None = None
    estimate: RecordEstimates | None = None


# Issue


class IssueSpec(WireModel):
    """What an issue's author set.

    `initiative`, `parent`, `discovered_from`, `duplicate_of` and `depends_on` read as in the default answer.
    `footprint` is every repo the change reaches, in footprint order.
    """

    title: str
    description: str | None
    acceptance: str | None
    footprint: list[FootprintMember]
    type: str
    deferred_until_date: dt.date | None
    waits_on_event: str | None
    autofix: bool
    initiative: InitiativeSummary | None
    parent: IssueSummary | None
    discovered_from: IssueSummary | None
    duplicate_of: IssueSummary | None
    labels: list[str]
    tags: list[str]
    refs: list[RecordRef]
    depends_on: list[IssueDependencySummary]


class IssueListedStatus(ScoreStanding):
    """What slate derives of an issue. `state` is its status, and `state_reason` is the reason given with a status change.

    A list composes `estimate` only where its `fields` selected it. Each row's estimate holds every
    estimate of the issue, so a whole list leaves it out. A row leaves the key out where the read
    did not select it or the issue has no estimate.
    """

    state: str
    state_reason: str | None
    conditions: list[Condition]
    id: UUID
    rank: float
    pinned_ts: dt.datetime | None
    pinned_by: str | None
    pinned_session: str | None
    pinned_via: str | None
    claim: Claim | None
    last_check: LastCheck | None
    check_request: CheckRequest | None
    effective_tags: list[str]
    pursuits: list[PursuitSummary]
    blocks: list[IssueDependencySummary]
    merge_held_by: list[IssueSummary]
    initiative_waits_on: list[RecordSummary]
    waiting_initiatives: list[RecordSummary]
    blocked_by: list[Blocker]
    child_count: int
    open_child_count: int
    comment_count: int
    is_blocked: bool
    is_ready: bool
    is_autofixable: bool
    landing: Landing
    estimate_id: int | None
    estimate: RecordEstimates | SkipJsonSchema[None] = absent_unless_set()
    closed_ts: dt.datetime | None
    closed_by: str | None


class IssueStatus(IssueListedStatus, ScoredReadOfOneRecord):
    """An issue's status read whole. `child_issues` is its default answer's `children`."""

    estimate: RecordEstimates | None = None
    child_issues: list[IssueSummary]


class IssueListedResource(ResourceEnvelope):
    kind: Literal['issue'] = 'issue'
    spec: IssueSpec
    status: IssueListedStatus


class IssueResource(ResourceEnvelope):
    kind: Literal['issue'] = 'issue'
    spec: IssueSpec
    status: IssueStatus


# Initiative


class InitiativeSpec(WireModel):
    """What an initiative's author set. `title` is its default answer's `name`, and `depends_on` each record its issues wait on."""

    title: str
    summary: str
    description: str | None
    autofix: bool
    tags: list[str]
    refs: list[RecordRef]
    pursuits: list[PursuitSummary]
    depends_on: list[RecordSummary]
    not_planned_steps: list[StepName]


class InitiativeListedStatus(ScoreStanding):
    state: str
    state_reason: str | None
    conditions: list[Condition]
    id: UUID
    rank: float
    pinned_ts: dt.datetime | None
    pinned_by: str | None
    pinned_session: str | None
    closed_ts: dt.datetime | None
    issue_count: int
    open_count: int
    completed_count: int
    canceled_count: int
    repos: list[str]
    claim: Claim | None
    last_check: LastCheck | None
    check_request: CheckRequest | None
    waiting_initiatives: list[RecordSummary]
    is_ready: bool
    steps: list[CheckedStep]
    stage: RecordStage


class InitiativeStatus(InitiativeListedStatus, ScoredReadOfOneRecord):
    """An initiative's status read whole. `issues` is each unclosed issue in it, in queue order."""

    issues: list[IssueListedResource] | None = None


class InitiativeListedResource(ResourceEnvelope):
    kind: Literal['initiative'] = 'initiative'
    spec: InitiativeSpec
    status: InitiativeListedStatus


class InitiativeResource(ResourceEnvelope):
    kind: Literal['initiative'] = 'initiative'
    spec: InitiativeSpec
    status: InitiativeStatus


# Idea


class IdeaSpec(WireModel):
    title: str
    description: str | None
    tags: list[str]
    refs: list[RecordRef]
    pursuits: list[PursuitSummary]


class IdeaListedStatus(ScoreStanding):
    """`state` is `open` until the idea ends, then how it ended, as `became.how` says."""

    state: str
    conditions: list[Condition]
    id: UUID
    rank: float | None
    pinned_ts: dt.datetime | None
    pinned_by: str | None
    pinned_session: str | None
    became: Became | None
    claim: Claim | None
    size: IdeaSize | None


class IdeaStatus(IdeaListedStatus, ScoredReadOfOneRecord):
    pass


class IdeaListedResource(ResourceEnvelope):
    kind: Literal['idea'] = 'idea'
    spec: IdeaSpec
    status: IdeaListedStatus


class IdeaResource(ResourceEnvelope):
    kind: Literal['idea'] = 'idea'
    spec: IdeaSpec
    status: IdeaStatus


# Pursuit


class PursuitSpec(WireModel):
    """What a pursuit's author set. `title` is its default answer's `name`, and `serves` the key of the big idea it serves."""

    title: str
    summary: str
    description: str | None
    measure: str | None
    serves: str | None


class PursuitStatusCommon(WireModel):
    state: str
    state_reason: str | None
    conditions: list[Condition]
    id: UUID
    closed_ts: dt.datetime | None
    ideas: list[RecordSummary]
    issues: list[RecordSummary]
    roadmap: PursuitRoadmap


class PursuitListedStatus(PursuitStatusCommon):
    initiatives: list[RecordSummary]


class PursuitStatus(PursuitStatusCommon, RecordPartsStatus):
    """A pursuit's status read whole. `initiatives` is each initiative in it, of every status, by number."""

    initiatives: list[InitiativeListedResource]
    changes: RecordChangesRead | None = None
    asked_as: int | None = None


class PursuitListedResource(ResourceEnvelope):
    kind: Literal['pursuit'] = 'pursuit'
    spec: PursuitSpec
    status: PursuitListedStatus


class PursuitResource(ResourceEnvelope):
    kind: Literal['pursuit'] = 'pursuit'
    spec: PursuitSpec
    status: PursuitStatus


# Worklog


class WorklogSpec(WireModel):
    """What opened the worklog set: its record, and the step of its life it performs."""

    record: RecordSummary
    step: StepName | None


class WorklogStatus(WireModel):
    """`children` names each pull request among its links."""

    state: WorklogState
    stage: WorklogStage
    conditions: list[Condition]
    sequence: int
    former_names: list[str]
    opened_by: str
    follows: str | None
    ended_ts: dt.datetime | None
    outcome: str | None
    ended_by: str | None
    held_until: dt.datetime | None
    claim: Claim | None
    waits: list[ClaimWait]
    amounts: AmountsByKind | None
    spans: list[WorklogSpan]
    links: list[WorklogLink]
    document_versions: list[DocumentVersionRef]
    children: list[ResourceName]


class WorklogResource(ResourceEnvelope):
    kind: Literal['worklog'] = 'worklog'
    spec: WorklogSpec
    status: WorklogStatus


# A record of any kind in a list across kinds


class RecordListedSpec(WireModel):
    title: str


class RecordListedStatus(WireModel):
    """`state` is `open` on an idea, the only state an idea listed across kinds can be in."""

    state: str
    conditions: list[Condition]
    placed_score: float | None


class RecordListedResource(ResourceEnvelope):
    kind: Literal['idea', 'initiative', 'issue', 'pursuit']
    spec: RecordListedSpec
    status: RecordListedStatus


class RecordResource(
    RootModel[Annotated[IssueResource | InitiativeResource | IdeaResource | PursuitResource, Field(discriminator='kind')]]
):
    """A record of any kind read by its number, whole. `kind` says which kind's resource it is."""


# Lists, writes and answers that embed a record


class IssueResourceList(WireModel):
    items: list[IssueListedResource]


class InitiativeResourceList(WireModel):
    items: list[InitiativeListedResource]


class IdeaResourceList(WireModel):
    """The open ideas as resources, and each ended idea as the default answer holds it.

    An ended idea's number names the record it became, or a number that a fold retired, so it is no
    idea's resource. `ended` keeps it, with `became` saying how it ended, what it became and when.
    """

    items: list[IdeaListedResource]
    ended: list[Idea]


class PursuitResourceList(WireModel):
    items: list[PursuitListedResource]


class WorklogResourceList(WireModel):
    """The worklogs as resources, and `feed_cursor`, where the change feed stood before they were read."""

    items: list[WorklogResource]
    feed_cursor: str


class RecordResourceList(WireModel):
    """Records of every kind as resources, and `feed_cursor`, where the change feed stood before they were read."""

    items: list[RecordListedResource]
    feed_cursor: str


class RecordResourceBatch(WireModel):
    """Several records read in one request, each as its read by number answers it, in the order asked.

    `missing` names each number that holds no record, and `failed` each whose record failed to compose.
    """

    items: list[RecordResource]
    missing: list[int]
    failed: list[RecordBatchFailure]


class IssueResourceWritten(Written):
    resource: IssueResource


class InitiativeResourceWritten(Written):
    resource: InitiativeListedResource


class IdeaResourceWritten(Written):
    resource: IdeaListedResource


class PursuitResourceWritten(Written):
    resource: PursuitListedResource


class WorklogResourceWritten(Written):
    resource: WorklogResource


WrittenRecordResource = Annotated[IssueResource | InitiativeListedResource | IdeaListedResource, Field(discriminator='kind')]


class RecordResourceWritten(Written):
    """A write whose record may be of more than one kind, such as a promotion. `resource.kind` says which."""

    resource: WrittenRecordResource


class IssueQueueRowResource(RecordQueueRow):
    kind: Literal['issue'] = 'issue'
    resource: IssueListedResource


class InitiativeQueueRowResource(RecordQueueRow):
    kind: Literal['initiative'] = 'initiative'
    resource: InitiativeListedResource


class IdeaQueueRowResource(RecordQueueRow):
    kind: Literal['idea'] = 'idea'
    resource: IdeaListedResource


QueueRowResource = Annotated[IssueQueueRowResource | InitiativeQueueRowResource | IdeaQueueRowResource, Field(discriminator='kind')]


class QueueOfResources(WireModel):
    """The queue with each row's record as its resource, under `resource` where the default row holds `record`."""

    queue: list[QueueRowResource]
    claimed: list[QueueRowResource]


class InitiativeProgressOfResources(WireModel):
    """An initiative's progress with the initiative, each issue and each queued row's record as its resource."""

    initiative: InitiativeListedResource
    states: IssueStateCounts
    running: list[IssueListedResource]
    waiting: list[IssueListedResource]
    blocked: list[IssueListedResource]
    next: list[QueueRowResource]
    closed: list[IssueListedResource]
    closed_since: dt.datetime | None = None
    closed_until: dt.datetime | None = None
    totals: WorkTotals
    burnup: list[BurnupStep]


class InitiativeProgressResourceList(WireModel):
    items: list[InitiativeProgressOfResources]
