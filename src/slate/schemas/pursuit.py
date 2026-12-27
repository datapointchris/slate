import datetime as dt
from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

from slate.models.worklog import StepName
from slate.schemas.not_null import NotNull
from slate.schemas.record import RecordModel
from slate.schemas.record import RecordSummary
from slate.schemas.record import SummaryText
from slate.schemas.record_parts import RecordParts
from slate.schemas.write_effects import Written

OneLine = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r'^[^\r\n]+$')]
# A big idea's key in the fleet vision's table: lowercase words joined by hyphens.
VisionKey = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r'^[a-z0-9]+(-[a-z0-9]+)*$')]


class PursuitSummary(RecordModel):
    """A pursuit as a record in it reads it: the number a write sets, and the name a person knows."""

    number: int
    name: str


class InPursuits(RecordModel):
    """A record read carrying the pursuits it is in, in number order."""

    pursuits: list[PursuitSummary] = []


class PursuitCreate(RecordModel):
    """`summary` says what the condition means, on one line. `measure` names the command that reads where it stands.

    `serves` is the key of the big idea it serves, from the fleet vision's table.
    """

    name: OneLine
    summary: SummaryText
    description: str | None = None
    measure: OneLine | None = None
    serves: VisionKey | None = None
    status: str = 'active'
    status_reason: str | None = None


class PursuitUpdate(RecordModel):
    """`closed_ts` is stamped on the move into a terminal status and cleared on reopen. A null `measure` or `serves` clears it."""

    name: NotNull[OneLine] = None
    summary: NotNull[SummaryText] = None
    description: str | None = None
    measure: OneLine | None = None
    serves: VisionKey | None = None
    status: NotNull[str] = None
    status_reason: str | None = None


class RoadmapPhaseWrite(RecordModel):
    """One phase of a roadmap set: the condition that ends it, in words, and each record in it by number."""

    model_config = ConfigDict(extra='forbid')

    ends_when: OneLine
    records: list[int] = Field(min_length=1)


class PursuitRoadmapWrite(RecordModel):
    """A pursuit's whole roadmap, applied in place of the one at `version`. The phases run in the order listed.

    An empty `phases` clears the roadmap. Every record it leaves out stays in the pursuit, outside
    the roadmap.
    """

    model_config = ConfigDict(extra='forbid')

    version: int = Field(ge=0)
    phases: list[RoadmapPhaseWrite]


class RoadmapRecord(RecordSummary):
    """A record in a roadmap phase, with where it stands.

    `is_open` is the rule every read across kinds asks. `stage` is the furthest planning step
    checked on it, null before any. `held_by` is the holder of its live claim, null where none
    holds it.
    """

    is_open: bool
    stage: StepName | None = None
    held_by: str | None = None


class RoadmapPhase(RecordModel):
    """One phase of a roadmap, in the order the phases run. `is_closed` holds once every record in it closes."""

    position: int
    ends_when: str
    is_closed: bool
    records: list[RoadmapRecord]


class PursuitRoadmap(RecordModel):
    """A pursuit's roadmap: its members ordered in phases, and the version a set names to replace it.

    `current_phase` is the position of the lowest phase holding an open record, and null where
    the roadmap holds no phase or every phase is closed. A pursuit with no roadmap has no phases.
    `measure_holds` is true once the pursuit completed, which it does once its measure holds, false
    while a measure names it and it has not completed, and null where nothing measures it. slate
    stores no reading of the measure itself, so the pursuit's status is that reading.
    """

    pursuit: int
    version: int
    current_phase: int | None = None
    measure_holds: bool | None = None
    phases: list[RoadmapPhase] = []


class Pursuit(RecordModel):
    """A pursuit and every idea, initiative and free issue in it, each by number and in number order, whatever its status.

    `measure` is null where nothing measures the pursuit yet, and `serves` where it names no big
    idea yet. `roadmap` orders some of its members in phases.
    """

    id: UUID
    number: int
    name: str
    summary: str
    description: str | None = None
    measure: str | None = None
    serves: str | None = None
    status: str
    status_reason: str | None = None
    created_ts: dt.datetime
    closed_ts: dt.datetime | None = None
    flow_id: str | None = None
    ideas: list[RecordSummary] = []
    initiatives: list[RecordSummary] = []
    issues: list[RecordSummary] = []
    roadmap: PursuitRoadmap


class PursuitDetail(Pursuit, RecordParts):
    """A pursuit with its claims, comments and documents."""


class PursuitWritten(Written):
    pursuit: Pursuit
