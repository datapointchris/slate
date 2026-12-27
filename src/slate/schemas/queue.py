"""The queue `slate next` reads: every kind of open work in the order to take it, and the held work apart."""

import datetime as dt
from typing import Annotated
from typing import Literal
from typing import get_args

from pydantic import Field

from slate.schemas.claim import ClaimWait
from slate.schemas.idea import Idea
from slate.schemas.initiative import Initiative
from slate.schemas.initiative import InitiativeSummary
from slate.schemas.issue import Issue
from slate.schemas.pursuit import PursuitSummary
from slate.schemas.ready_filter import ReadyFilter
from slate.schemas.record_scores import Band
from slate.schemas.wire_model import WireModel

# What a row asks of whoever takes it, in the order work moves through them. An idea is discussed and
# a decision issue decided. An initiative and any other issue take the worklog's steps, so every
# `StepName` is one of these.
Step = Literal['discuss', 'shape', 'design', 'preflight', 'decide', 'build', 'retro']
QUEUE_STEPS: list[str] = list(get_args(Step))
# The steps only the queue names.
DISCUSS: Step = 'discuss'
DECIDE: Step = 'decide'

# What set a row's place, one hop back. `own` is its own placed score, `pin` its own pin, and
# `initiative` the slot of the initiative holding it. `parent` and `waiter` raised it just ahead of
# its open parent or of an issue depending on it, which the row's `raised_by` names. `roadmap` is
# the current phase of an active pursuit's roadmap, which sorts ahead of every placed score.
PlacedBy = Literal['own', 'pin', 'initiative', 'parent', 'waiter', 'roadmap']


class QueueFilter(ReadyFilter):
    """`GET /queue`'s filters. A filter `reads_only_issues` in `services/work_queue.py` names leaves the ideas and initiatives out."""

    step: Step | None = Field(None, description=f'Only rows at this step: {", ".join(QUEUE_STEPS)}')
    type: str | None = Field(None, description='An issue type. Leaves out every idea and initiative.')
    for_record: int | None = Field(
        None,
        description='A record number. Reads its own open work and every open issue it transitively waits on, ready or not, in queue order.',
    )


class PathOverlap(WireModel):
    """Held work changing paths this row's work changes: who holds it, until when, and each path the two share.

    `kind` is `initiative` for a claimed plan, whose every open issue counts, and `issue` for one
    claimed issue. Each path is `<repo>:<path>`, taken from `meeting` in either direction, so a
    directory on one side and the files under it on the other are both named.
    """

    number: int
    kind: Literal['issue', 'initiative'] = 'issue'
    title: str
    holder: str
    expires_ts: dt.datetime
    paths: list[str]


class ReadyOverlap(WireModel):
    """Another free ready issue changing paths this free issue changes, and each path the two share, as `<repo>:<path>`."""

    number: int
    title: str
    paths: list[str]


class QueueRowBase(WireModel):
    """`score` is the placed score the row sorts at: its slot's, or that of the slot of the issue that raised it.

    It is null for an unscored slot, which sorts after every scored slot outside a roadmap's current
    phase, oldest first. `band` is the band of the record's effective score now, as
    `GET /records/{number}` reads it, and `score_inherited_from` names the record whose score it
    took, where that is not its own. A band moves as scores move. The row's place moves when an
    upkeep pass places its slot again. A row in a roadmap's current phase also moves as its phase
    advances, as focus usage shifts between pursuits, and as the roadmap's waits change.

    `holder` is who holds a claimed row, and null in the queue. `held_through` is the initiative
    whose live claim holds it, and null where the row's own claim does or nothing does. A row with
    `held_through` has no claim of its own, so `holder` holds the initiative and cannot extend or
    release the issue. `overlaps` names the held work that changes the same paths, so the collision
    shows before anyone takes it. An issue's row reads each claimed plan and each other claimed
    issue. An initiative's row reads every open issue of its plan, ready or blocked, against each
    claimed plan and each claimed issue. `ready_overlaps` names, on a free issue's row, each other
    free ready row that changes the same paths. Nobody holds either one, so taking both at once
    collides.
    `pinned` says a pin put the row ahead of every score: its own, its initiative's, or that of
    what waits on it. The record's `pinned_ts` is set only where its own pin is. `placed_by` says
    what set the row's place, one hop back. `raised_by` is the issue whose wait put this one ahead
    of its own place, which refuses a rank move beside it.
    """

    number: int
    title: str
    step: Step
    score: float | None = None
    band: Band = 'unscored'
    score_inherited_from: int | None = None
    pinned: bool = False
    placed_by: PlacedBy
    raised_by: int | None = None
    holder: str | None = None
    held_through: int | None = None
    overlaps: list[PathOverlap] = []
    ready_overlaps: list[ReadyOverlap] = []


class RecordQueueRow(QueueRowBase):
    """`unblocks`, `round` and `also_in_claimed_plans` are filled only under `for_record`.

    `unblocks` is each issue in that record's work waiting on this one directly. `round` is an
    issue's place among that work's rounds: round 1 waits on nothing open, and each later round
    waits only on rounds before it, so a round's issues can start at once. A merge edge holds no
    start, so it never moves a round, and `merge_held_by` names it.
    `also_in_claimed_plans` names, on a queued issue, each other initiative under a live claim
    whose plan holds it too, earliest claim first. A read of the issue's own initiative queues it
    whichever claim came first, so its coordinator sees the plan whole.
    """

    unblocks: list[int] = []
    round: int | None = None
    also_in_claimed_plans: list[int] = []


class IssueRow(RecordQueueRow):
    kind: Literal['issue'] = 'issue'
    record: Issue


class InitiativeRow(RecordQueueRow):
    kind: Literal['initiative'] = 'initiative'
    record: Initiative


class IdeaRow(RecordQueueRow):
    kind: Literal['idea'] = 'idea'
    record: Idea


QueueRow = Annotated[IssueRow | InitiativeRow | IdeaRow, Field(discriminator='kind')]


class Queue(WireModel):
    """`queue` is the unheld work, first row next. `claimed` is the held work, by holder, then in queue order."""

    queue: list[QueueRow]
    claimed: list[QueueRow]


class QueueMove(WireModel):
    """Where one move takes a queued row, as the rank write's own rules decide it.

    `beside` is the record that write names: `before` it to move the row ahead, `after` it to move
    the row behind. `passes` lists each queued row that ends up on the row's other side, nearest
    first. `refused` is why the write would be refused, in its own words, and `beside` is then null.
    """

    beside: int | None = None
    passes: list[int] = []
    refused: str | None = None


class QueueRowMoves(WireModel):
    """A queued row's move ahead of the row above it, and behind the row below it."""

    ahead: QueueMove
    behind: QueueMove


class QueueBoardRow(QueueRowBase):
    """One row of the queue with only what a board draws of it, and no record body.

    `initiative` is an issue's initiative, as an issue's read names it, and `pursuits` that
    initiative's for an issue, else the record's own. `repos` is each repo an issue's footprint
    reaches, or each repo an initiative's issues reach. `open_count` is an initiative's unclosed issues. `waits_on` is each
    open record an initiative waits on, by number, whose wait blocks its issues. `expires_ts` and `waiting` are those of the claim holding a
    claimed row, which is the initiative's where `held_through` is set. `slot` is the record whose
    slot holds the row's place: its own, its initiative's, or the slot of the issue that raised it,
    however many hops back. `moves` says where a move ahead or behind takes a queued row, and is
    null on a claimed row, which holds no place in the order drawn.
    """

    kind: Literal['issue', 'initiative', 'idea']
    slot: int
    moves: QueueRowMoves | None = None
    initiative: InitiativeSummary | None = None
    repos: list[str] = []
    pursuits: list[PursuitSummary] = []
    open_count: int | None = None
    waits_on: list[int] = []
    expires_ts: dt.datetime | None = None
    waiting: ClaimWait | None = None


class QueueBoard(WireModel):
    """Every open row of the queue, slim, in the order `Queue` lists them: `queue` first row next, `claimed` by holder."""

    read_ts: dt.datetime
    queue: list[QueueBoardRow]
    claimed: list[QueueBoardRow]
