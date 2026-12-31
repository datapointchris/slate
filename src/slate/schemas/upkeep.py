"""What the upkeep routes answer: what waits, a pass, its brief, its findings, and what its finish and undo did.

`docs/upkeep.md` says what each part is for. The CLI commits a JSON Schema of each `--json` output
beside its commands, and the data catalog generates its contracts from those files.
"""

import datetime as dt
from typing import Annotated
from typing import Any
from typing import Literal
from typing import get_args

from pydantic import ConfigDict
from pydantic import Field
from pydantic import WithJsonSchema

from slate.models.upkeep_pass import FindingKind
from slate.models.upkeep_pass import FindingState
from slate.models.upkeep_pass import PassState
from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written


class UpkeepPassRead(WireModel):
    """One pass. `from_cursor` and `to_cursor` bound the changes it read, after the first and up to the second.

    `restored` says the pass before it read an older epoch of the feed, so this one opened at its
    epoch's start. `writes` counts the trail rows stamped with it. `owed` counts the findings it
    briefed that are still unsettled.
    """

    id: int
    state: PassState
    opened_by: str
    opened_session: str | None
    opened_ts: dt.datetime
    lease_until_ts: dt.datetime
    epoch: int
    from_cursor: str
    to_cursor: str
    restored: bool
    ended_ts: dt.datetime | None
    ended_by: str | None
    undone_ts: dt.datetime | None
    undone_by: str | None
    writes: int
    owed: int


# Upkeep adds kinds as it learns to find more, so the wire carries an open string while slate writes only the kinds it knows.
OpenFindingKind = Annotated[
    FindingKind,
    WithJsonSchema(
        {
            'type': 'string',
            'description': (
                'What the brief computed. Upkeep adds kinds, so a reader keeps a kind it does not know. '
                'The known kinds: ' + ', '.join(get_args(FindingKind)) + '.'
            ),
        }
    ),
]


class UpkeepFinding(WireModel):
    """Something that the brief computed for an agent to judge, kept until it is settled.

    `numbers` are the records it names, and a stamped write to any of them or `leave` settles it. A
    `missing_paths` finding settles on no other write than one giving its issue paths, and a
    `no_pursuit` finding on none but a placement in a pursuit. A `due` finding settles once its
    record is checked, closed or accepted, and `leave` refuses it. `found_pass` computed it first
    and `briefed_pass` carried it last.
    """

    id: int
    key: str
    kind: OpenFindingKind
    numbers: list[int]
    summary: str
    detail: dict[str, Any]
    state: FindingState
    found_pass: int
    briefed_pass: int
    settled_pass: int | None
    settled_ts: dt.datetime | None
    note: str | None


class ChangedRecord(WireModel):
    """Every change the pass read on one record, its own rows and the rows hanging off it together.

    `number` is null for a row no record holds any more. `filed` says the record was created in the
    range. `fields` names each column written, and `writers` each actor, with `@<session>` where a
    session wrote.
    """

    number: int | None
    kind: str | None
    title: str | None
    filed: bool
    tables: list[str]
    operations: list[str]
    fields: list[str]
    writers: list[str]
    rows: int


class HeldField(WireModel):
    """A field upkeep may not write: a person wrote it after a pass did, or an undo wrote it back."""

    number: int
    table: str
    field: str
    written_by: str
    written_ts: dt.datetime
    by_undo: bool


class HeldRecord(WireModel):
    """A record upkeep may not write, because another holder's claim on it, or on the plan holding it, is live."""

    number: int
    holder: str
    expires_ts: dt.datetime
    through: int | None = None


class UnscoredSlot(WireModel):
    """A slot with no benefit judged, for the agent to judge with `--benefit-per-week` and `--benefit-reason`.

    `listed_because` is `changed` where a change since the last pass touched it, a filing included.
    It is `claim_ended` where a claim stopped holding it since the last pass opened, so that pass may
    have been refused its judgment. It is `asked` where the runner asked for more with `slate upkeep
    run --unscored`. `judged` turns true once a benefit is written, so a brief read again shows what
    is left.
    """

    number: int
    kind: str
    title: str | None
    listed_because: Literal['changed', 'claim_ended', 'asked']
    judged: bool


class UnsizedIdea(WireModel):
    """An idea for the agent to size with `slate ideas size`: how many issues its work would take once planned.

    `listed_because` is `unsized` where no size was ever judged, and `description_changed` where its
    description changed after the judgment. `sized` turns true once a size is judged against the
    description as it reads now, so a brief read again shows what is left. An idea promoted or
    folded since the pass opened reads with no title.
    """

    number: int
    title: str | None
    listed_because: Literal['unsized', 'description_changed']
    sized: bool


class FindingRecord(WireModel):
    """A record that a finding names, as the agent judging the finding reads it.

    `title` is an initiative's or a pursuit's name. `status` is null for an idea, which has none.
    `summary` is an initiative's or a pursuit's, and null for the other kinds. `initiative` is the
    number of an issue's initiative, and null where the issue sits in none or the record is no issue.
    """

    number: int
    kind: str
    title: str
    status: str | None
    summary: str | None
    description: str | None
    initiative: int | None


class ActivePursuit(WireModel):
    """A pursuit the agent may place an issue in: the number `--pursuit` takes, its name, and what it means."""

    number: int
    name: str
    summary: str


class UpkeepBrief(WireModel):
    """What a pass reads and what it owes: the changes since the last finished pass, and each finding to judge.

    `owed` are findings earlier passes left unsettled, which head the brief. `findings` are those
    this pass computed, each keyed by its `kind`, in the order `FINDING_KINDS` lists the kinds.
    `finding_records` holds each record that an owed or new finding names, in number order, so the
    agent judges a finding without reading its records. `finding_records_missing` names each number
    a finding names that holds no record now, which the agent reads itself.
    `pursuits` lists each active pursuit in number order where either holds a `no_pursuit` finding,
    and is empty otherwise.
    `unscored` lists each slot the agent judges a benefit for, in `cost_unit` per week. `unsized`
    lists each idea the agent judges a size for.
    `watermark_age_seconds` is how long the oldest committed change has waited behind the feed's
    watermark. `more_waiting` counts the changes after this pass's range, which the next pass reads.
    """

    upkeep_pass: UpkeepPassRead
    changes_read: int
    changes: list[ChangedRecord]
    owed: list[UpkeepFinding]
    findings: list[UpkeepFinding]
    finding_records: list[FindingRecord]
    finding_records_missing: list[int]
    pursuits: list[ActivePursuit]
    held_by_person: list[HeldField]
    held_by_claim: list[HeldRecord]
    unscored: list[UnscoredSlot]
    unsized: list[UnsizedIdea]
    cost_unit: str
    watermark_age_seconds: float
    more_waiting: int


class UpkeepPending(WireModel):
    """What a pass would act on now, read before any model starts.

    `changes` counts writes by anyone but a pass to the fields and edges a brief reads, `filings`
    the new records among them. `due` counts records due for a check, less those set aside.
    `claims_ended` counts the unscored slots that a claim stopped holding since the last finished
    pass opened, where no live claim holds them now. That pass may have been refused their judgment.
    `waiting_records` counts each record that is due, changed or let go by a claim, and
    `waiting_since` is when the longest of them started waiting. `waiting` is true where no pass is
    live and either 20 records wait or one has waited 12 hours. The other counts leave `waiting`
    alone, because none needs an agent to read a brief. `unscored` counts the open slots with no benefit judged
    in the cost unit in force, which a runner opens a pass with `--unscored` to judge. `pathless`
    counts the open issues naming no paths, and `pursuitless` the ideas and the issues in no
    initiative reaching no pursuit, that no finding named before and no live claim holds. A runner opens a pass with
    `--pathless` or `--pursuitless` to raise them. `rescorings`
    counts the judged benefits and applied weights files since the last pass, by anyone but a pass.
    A runner places those by opening a pass and finishing it with no agent. `open_pass` is the pass
    still open, live or lapsed.
    """

    waiting: bool
    waiting_records: int
    waiting_since: dt.datetime | None
    changes: int
    filings: int
    due: int
    claims_ended: int
    unscored: int
    pathless: int
    pursuitless: int
    rescorings: int
    open_pass: UpkeepPassRead | None
    from_cursor: str
    watermark_age_seconds: float


class UpkeepRun(WireModel):
    """How a runner opens a pass. Each count asks for up to that many more records, head of today's order first.

    `unscored` asks for unscored slots. `pathless` asks for open issues that name no paths, and
    `pursuitless` for ideas and issues in no initiative that reach no pursuit. Each of those two lists only
    records no finding named before, and counts its kind's owed findings against the number asked.
    """

    model_config = ConfigDict(extra='forbid')

    unscored: int = Field(default=0, ge=0, le=1000)
    pathless: int = Field(default=0, ge=0, le=1000)
    pursuitless: int = Field(default=0, ge=0, le=1000)


class UpkeepPassOpened(Written):
    brief: UpkeepBrief


class UpkeepWrite(WireModel):
    """One trail row that the pass stamped, with the record it reached and what it changed."""

    number: int | None
    table: str
    operation: str
    fields: list[str]
    changed_ts: dt.datetime


class UpkeepLine(WireModel):
    """One line of the notification: what kind of write or finding it is, and its words."""

    label: str
    text: str


class PlacedSlot(WireModel):
    """A record the finish placed at a new effective score, null where it lost its score."""

    number: int
    placed_from: float | None
    placed_at: float | None


class UpkeepSummary(WireModel):
    """What a pass did: its changes read, its stamped writes, its placements, and its findings settled and still owed.

    `lines` are the notification's lines after its head, one per write or finding a person reads.
    `placed` lists each slot whose score moved past the replace threshold. `undo` is the command
    that reverses the pass, and it leaves placements to the next finish.
    """

    upkeep_pass: UpkeepPassRead
    changes_read: int
    writes: list[UpkeepWrite]
    placed: list[PlacedSlot]
    written: list[UpkeepFinding]
    left: list[UpkeepFinding]
    owed: list[UpkeepFinding]
    lines: list[UpkeepLine]
    undo: str


class UpkeepPassFinished(Written):
    summary: UpkeepSummary


class UpkeepPassShown(WireModel):
    """One pass whole: its summary as of now, and every finding it computed or carried."""

    summary: UpkeepSummary
    findings: list[UpkeepFinding]


class UpkeepPassRenewed(Written):
    upkeep_pass: UpkeepPassRead


class UpkeepLeave(WireModel):
    findings: list[int] = Field(min_length=1, description='The ids of the findings judged and left as they are')
    note: str | None = Field(None, description='Why they are left')


class UpkeepFindingsLeft(Written):
    left: list[UpkeepFinding]


class UndoneField(WireModel):
    """A field undo reached: written back where the pass's value still held, else left and named."""

    number: int | None
    table: str
    record_id: str
    field: str
    outcome: Literal['written_back', 'moved_since', 'no_undo']
    pass_value: Any = None
    value_now: Any = None
    written_back: Any = None


class UpkeepPassUndone(Written):
    upkeep_pass: UpkeepPassRead
    fields: list[UndoneField]
