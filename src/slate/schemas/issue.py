import datetime as dt
from typing import Annotated
from typing import Any
from uuid import UUID

from pydantic import AfterValidator
from pydantic import ConfigDict
from pydantic import PrivateAttr
from pydantic import StringConstraints
from pydantic import model_validator

from slate.models.issue import DependencyHolds
from slate.schemas.claim import Claim
from slate.schemas.cost_rates import Pricing
from slate.schemas.footprint import FootprintMember
from slate.schemas.initiative import InitiativeRef
from slate.schemas.initiative import InitiativeSummary
from slate.schemas.not_null import NotNull
from slate.schemas.pursuit import InPursuits
from slate.schemas.record import Actor
from slate.schemas.record import RecordModel
from slate.schemas.record import RecordSummary
from slate.schemas.record_check import CheckRequest
from slate.schemas.record_check import LastCheck
from slate.schemas.record_parts import RecordParts
from slate.schemas.record_ref import RecordRef
from slate.schemas.record_ref import RefText
from slate.schemas.record_scores import Estimate
from slate.schemas.record_scores import RecordEstimates
from slate.schemas.record_scores import ScoreStanding
from slate.schemas.resource_condition_types import ReadyReason
from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written

# An issue answers to its UUID or its number, and the API resolves either. `str`
# is in the union because a CLI forwards what was typed, so a number arrives as "42".
IssueRef = UUID | int | str

Slug = Annotated[str, StringConstraints(pattern=r'^[a-z0-9]+(-[a-z0-9]+)*$')]

# A path is a prefix, as a git pathspec without wildcards is: a directory covers everything under it.
# Two globs can meet in ways no prefix test sees, so a wildcard is refused rather than read literally.
PATH_WILDCARDS = frozenset('*?[')

IN_AN_INITIATIVE_TAKES_ITS_PURSUITS = (
    "An issue in an initiative reads its initiative's pursuits and holds none of its own. "
    'Place the initiative with `slate initiatives edit <n> --pursuit`, or move the issue out of it first.'
)


def normalized_path(raw: str) -> str:
    """The path as `services/issue_paths.py` compares it: segments joined by `/`, with no `.`, no empty segment and no leading `/`."""
    segments = [segment for segment in raw.strip().split('/') if segment not in ('', '.')]
    if not segments:
        raise ValueError(f'{raw!r} names no file or directory. A path is relative to the repo root, such as cli/internal/cli.')
    if '..' in segments:
        raise ValueError(f'{raw!r} climbs out with "..". A path is relative to the repo root.')
    if PATH_WILDCARDS & set(raw):
        raise ValueError(f'{raw!r} is a glob. A path names a file or a directory, and a directory covers everything under it.')
    return '/'.join(segments)


IssuePath = Annotated[str, AfterValidator(normalized_path)]


def distinct_paths(paths: list[str]) -> list[str]:
    return sorted(set(paths))


IssuePaths = Annotated[list[IssuePath], AfterValidator(distinct_paths)]

RepoName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

OLD_FOOTPRINT_KEYS = ('repo', 'paths')


class DeclaredFootprintMember(WireModel):
    """A repo a write declares, with the paths the change makes there, each relative to that repo's root."""

    model_config = ConfigDict(extra='forbid')

    repo: RepoName
    paths: IssuePaths = []


def distinct_members(members: list[DeclaredFootprintMember] | None) -> list[DeclaredFootprintMember] | None:
    if members is not None and len({member.repo for member in members}) < len(members):
        raise ValueError('footprint names a repo twice. Give each repo once, with every path it changes there')
    return members


DeclaredFootprint = Annotated[list[DeclaredFootprintMember], AfterValidator(distinct_members)]


def refuse_old_footprint_keys(data: Any) -> Any:
    """Refuse `repo` and `paths` by name, so a client still sending them learns to send `footprint`, and how to get a CLI that does."""
    if isinstance(data, dict) and (sent := [key for key in OLD_FOOTPRINT_KEYS if key in data]):
        raise ValueError(
            f'{" and ".join(sent)} {"is" if len(sent) == 1 else "are"} not a field: footprint names each repo an issue reaches, '
            'with its paths there. `slate update` installs a CLI that sends it'
        )
    return data


class IssueSummary(RecordModel):
    """Enough of another issue to print it beside this one without fetching it."""

    id: UUID
    number: int
    title: str
    status: str


class IssueDependencySummary(IssueSummary):
    """An issue at the other end of a dependency, with what the edge holds: the dependent's `start`, or only its `merge`.

    `initiative` is that issue's own, null where it is in none, and its status says whether the
    issue's plan is shelved.
    """

    holds: DependencyHolds
    initiative: InitiativeSummary | None = None


def none_when_blank(text: str | None) -> str | None:
    return (text.strip() or None) if text else None


# An outside event in words. Blank text reads as no event, so an empty value ends the wait.
EventWaitedOn = Annotated[str | None, AfterValidator(none_when_blank)]


class IssueCreate(RecordModel):
    """`status` takes `incoming` for work filed by a machine, which waits there until accepted.

    `footprint` declares every repo the change reaches, each with the files and directories the work
    changes there. `refs` are linked as the caller, each once.
    `pin_for` and `pin_via` travel together: a service carries the pin of the person `pin_for` names,
    and `pin_via` is the ref that carried it to them.
    `pursuits` places an issue in no initiative, because one in an initiative reads its initiative's.
    `autofix` is the filer's choice, and an issue in no initiative and under no parent must send it.
    """

    model_config = ConfigDict(from_attributes=True, extra='forbid')

    title: str
    description: str | None = None
    acceptance: str | None = None
    footprint: DeclaredFootprint | None = None
    type: str = 'task'
    status: str = 'open'
    deferred_until_date: dt.date | None = None
    waits_on_event: EventWaitedOn = None
    autofix: bool | None = None
    initiative: InitiativeRef | None = None
    parent: IssueRef | None = None
    discovered_from: IssueRef | None = None
    labels: list[Slug] = []
    tags: list[str] = []
    pursuits: list[int] = []
    depends_on: list[IssueRef] = []
    refs: list[RefText] = []
    pin_for: Actor | None = None
    pin_via: RefText | None = None

    @model_validator(mode='before')
    @classmethod
    def refuse_repo_and_paths(cls, data: Any) -> Any:
        return refuse_old_footprint_keys(data)

    @model_validator(mode='after')
    def pin_names_its_person_and_carrier(self):
        if (self.pin_for is None) != (self.pin_via is None):
            raise ValueError('pin_for and pin_via go together: the person whose pin it is, and the ref that carried it')
        return self

    @model_validator(mode='after')
    def pursuits_only_without_an_initiative(self):
        if self.pursuits and self.initiative is not None:
            raise ValueError(IN_AN_INITIATIVE_TAKES_ITS_PURSUITS)
        return self


class IssueUpdate(RecordModel):
    """Status moves through here, and the server stamps what a transition implies.

    `closed_ts` is never sent: closing stamps it, and ends the issue's claim as
    a side effect the answer names. `closed_by` names who is closing it and is accepted only with the
    status that closes an open issue; the server stamps the signed-in user's
    email when it is left out. `duplicate_of` is accepted only alongside
    `status: canceled`, and `labels`, `tags` and `pursuits` each replace the issue's whole
    set. `pursuits` is refused on an issue that stays in an initiative.

    `footprint` replaces every member, declaring each repo it names with its paths and removing each
    other member, whoever added it.
    """

    model_config = ConfigDict(from_attributes=True, extra='forbid')

    title: NotNull[str] = None
    description: str | None = None
    acceptance: str | None = None
    footprint: NotNull[DeclaredFootprint] = None
    type: NotNull[str] = None
    status: NotNull[str] = None
    status_reason: str | None = None
    deferred_until_date: dt.date | None = None
    waits_on_event: EventWaitedOn = None
    autofix: NotNull[bool] = None
    initiative: InitiativeRef | None = None
    parent: IssueRef | None = None
    discovered_from: IssueRef | None = None
    duplicate_of: IssueRef | None = None
    closed_by: Actor | None = None
    labels: NotNull[list[Slug]] = None
    tags: NotNull[list[str]] = None
    pursuits: NotNull[list[int]] = None

    @model_validator(mode='before')
    @classmethod
    def refuse_repo_and_paths(cls, data: Any) -> Any:
        return refuse_old_footprint_keys(data)


class Blocker(RecordSummary):
    """An open record holding an issue back. `through_initiative` is the initiative whose wait holds it, else null."""

    through_initiative: int | None = None


class Landing(WireModel):
    """How an issue lands, read from the last `Lands:` line of its description.

    `kind` is main, pull-request-with-round, pull-request, no-commit or unknown, and a later release
    may name more. It reads `unknown` for no line, and for a line that names none of the others.
    `line` is the text after `Lands:` on the line read, and null where the description holds none.
    """

    kind: str
    line: str | None


class Issue(InPursuits, ScoreStanding):
    """An issue travels with everything a list row needs, so no client fans out.

    The queue sorts by the score, which `ScoreStanding` carries. `is_ready` says whether an agent could take it
    now, whatever its type; the queue gives a decision its own step.
    `autofix` is the issue's own setting, and `is_autofixable` is false when it,
    its initiative's or an unclosed parent's is false. `footprint` is every repo the
    change reaches, in footprint order. `claim` is the issue's
    unended claim, live or expired, and null when nobody holds it. `rank` orders
    it among its initiative's issues. `initiative_waits_on` is each record an
    unclosed issue waits on through its initiative, open or closed, as
    `depends_on` holds every dependency. `blocked_by` is each open record holding
    it back now, whatever the cause, and is empty exactly when `is_blocked` is
    false. Each entry of `depends_on` and `blocks` carries that issue's own `initiative`, and
    says what its edge `holds`: the dependent's `start`, or only its `merge`.
    `merge_held_by` is each unclosed issue that a merge edge waits on, which holds the merge of
    this issue's pull request and leaves `is_ready` alone.
    `waiting_initiatives` is each initiative waiting on this issue. `tags` is the
    issue's own, which a write sets, and `effective_tags` its own plus its initiative's, which a
    `tag` filter matches. `pursuits` is its initiative's where it is in one, else its own.
    `flow_id` is the flow of the work that filed it. `last_check` is its latest check, and
    `check_request` someone asking that it be checked next, each null where there is none.
    `refs` is each key or URL that the issue names as what it came from, oldest first.
    `pinned_via` is the ref that carried a person's pin into a service's filing, such as a capture
    marked now, and null where the person pinned it themselves. `landing` is how the issue lands, as
    its description's last `Lands:` line names it. `estimate_id` is the id of its latest estimate,
    null where it has none, so a reader sees that a new estimate was written without reading it.
    """

    id: UUID
    number: int
    title: str
    description: str | None = None
    acceptance: str | None = None
    footprint: list[FootprintMember] = []
    type: str
    status: str
    status_reason: str | None = None
    rank: float
    pinned_ts: dt.datetime | None = None
    pinned_by: str | None = None
    pinned_session: str | None = None
    pinned_via: str | None = None
    flow_id: str | None = None
    deferred_until_date: dt.date | None = None
    waits_on_event: str | None = None
    claim: Claim | None = None
    last_check: LastCheck | None = None
    check_request: CheckRequest | None = None
    autofix: bool
    initiative: InitiativeSummary | None = None
    parent: IssueSummary | None = None
    discovered_from: IssueSummary | None = None
    duplicate_of: IssueSummary | None = None
    labels: list[str] = []
    tags: list[str] = []
    effective_tags: list[str] = []
    refs: list[RecordRef] = []
    depends_on: list[IssueDependencySummary] = []
    blocks: list[IssueDependencySummary] = []
    merge_held_by: list[IssueSummary] = []
    initiative_waits_on: list[RecordSummary] = []
    waiting_initiatives: list[RecordSummary] = []
    blocked_by: list[Blocker] = []
    child_count: int = 0
    open_child_count: int = 0
    comment_count: int = 0
    is_blocked: bool
    is_ready: bool
    is_autofixable: bool
    landing: Landing
    estimate_id: int | None = None
    created_ts: dt.datetime
    updated_ts: dt.datetime
    closed_ts: dt.datetime | None = None
    closed_by: str | None = None
    # The reason that the resource's `Ready` condition names, set from the readiness that the read
    # measured. No default answer carries it.
    _ready_reason: ReadyReason | None = PrivateAttr(default=None)
    # The latest estimate, whose compactions the resource's `FitsOneSession` condition prices. No
    # default answer carries it beyond `estimate_id`.
    _latest_estimate: Estimate | None = PrivateAttr(default=None)
    # Every estimate of the issue, which a list's resource carries as `status.estimate` where its
    # `fields` selected that path. No default answer carries it.
    _estimates: RecordEstimates | None = PrivateAttr(default=None)
    # The cost rates and weights that the same condition prices at. No answer carries them.
    _pricing: Pricing | None = PrivateAttr(default=None)


class IssueDetail(Issue, RecordParts):
    """An issue with its children, claims, comments and documents."""

    children: list[IssueSummary] = []


class IssueLabelCreate(RecordModel):
    slug: Slug
    group_slug: Slug | None = None
    description: str | None = None


class IssueLabelUpdate(RecordModel):
    """The slug is the key and never changes; renaming is delete plus create."""

    group_slug: Slug | None = None
    description: str | None = None


class IssueLabel(RecordModel):
    slug: str
    group_slug: str | None = None
    description: str | None = None
    open_issue_count: int = 0


class IssueWritten(Written):
    issue: IssueDetail


class IssueLabelWritten(Written):
    label: IssueLabel


class IssueLabelDeleted(Written):
    """`deleted` is the label as it stood, its count the unclosed issues that carried it."""

    deleted: IssueLabel
