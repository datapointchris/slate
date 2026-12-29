from typing import Literal

from slate.schemas.claim import ClaimWaitKind
from slate.schemas.issue import IssueLabel
from slate.schemas.record import RecordModel
from slate.schemas.tag import Tag
from slate.schemas.worklog import WorklogStep


class FieldPath(RecordModel):
    """One path a kind answers, and each derivation its read composes for it, as `fields` names it."""

    path: str
    needs: list[str]


class FieldKind(RecordModel):
    """What one kind's or one answer's `fields` takes: `kind` is a resource kind, or the name of a default answer's schema."""

    kind: str
    paths: list[FieldPath]


class FieldGroup(RecordModel):
    """A field group the OpenAPI document publishes, and the keys it names wherever an answer carries it."""

    name: str
    keys: list[str]


class FieldSet(RecordModel):
    """A named set of fields. Each member is a path, a field group or another set."""

    name: str
    members: list[str]


class RouteTakingFields(RecordModel):
    """A route that takes `fields`, the kinds its paths name, whether it cuts its resources or its default answer, and its media type."""

    route: str
    cuts: Literal['resource', 'answer']
    media_type: str
    kinds: list[str]


class FieldVocabulary(RecordModel):
    """What `fields` takes on each route: each kind's paths, the field groups, the named sets, and the routes."""

    kinds: list[FieldKind]
    groups: list[FieldGroup]
    sets: list[FieldSet]
    routes: list[RouteTakingFields]


class Vocabulary(RecordModel):
    """Every value a closed field accepts, for a client building its pickers.

    A list one noun's field alone takes is named for that noun.
    `worklog_steps` comes in position order, the order a record goes through them. `queue_steps` is
    what a `GET /queue` row asks for: every worklog step, with `discuss` for an idea and `decide` for
    a decision issue, in the order work moves through them. `tags` is what every kind's `--tag` takes.
    `check_verdicts` is what a check on an issue or an initiative may find. `claim_wait_kinds` is
    each kind a claim's wait may name, in its declared order, with what it means. `idea_endings` is each
    `how` that an item of `GET /ideas` reads in `became`. `bands` is each band of a score, fastest
    payback first, as `GET /issues?band=` takes it. `fields` is what each route's `fields` takes.
    """

    issue_statuses: list[str]
    issue_types: list[str]
    initiative_statuses: list[str]
    pursuit_statuses: list[str]
    document_kinds: list[str]
    check_verdicts: list[str]
    claim_wait_kinds: list[ClaimWaitKind]
    idea_endings: list[str]
    bands: list[str]
    worklog_steps: list[WorklogStep]
    queue_steps: list[str]
    labels: list[IssueLabel]
    tags: list[Tag]
    fields: FieldVocabulary
