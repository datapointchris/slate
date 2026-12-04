"""Each record's default answer as the fleet's resource, and the read of one record that composes it whole.

A resource is a projection of the default answer: every key lands at one path, so both answers
read the same rows once. `carried` copies each field that the target names from the answer's
field of the same name, and a kind names the few that move. Only a read of one record composes
more: its score and estimate, its latest changes, an initiative's issues, a pursuit's initiatives,
and the pull requests its worklogs linked.
"""

import re
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import get_args
from urllib.parse import quote

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.issue import HOLDS_START
from slate.models.record import Kind
from slate.models.record_redirect import RedirectReason
from slate.schemas import resource as shape
from slate.schemas.queue import IdeaRow
from slate.schemas.queue import InitiativeRow
from slate.schemas.queue import IssueRow
from slate.services.estimates import record_estimates
from slate.services.idea_views import idea_detail
from slate.services.initiative_views import counted_initiatives
from slate.services.initiative_views import initiative_detail
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import ISSUE_LOAD_OPTIONS
from slate.services.issue_views import calendar_now
from slate.services.issue_views import issue_detail
from slate.services.issue_views import issue_views
from slate.services.issue_views import list_order
from slate.services.pursuits import pursuit_detail
from slate.services.record_changes import record_changes
from slate.services.record_scores import Scores
from slate.services.record_scores import score_all
from slate.services.record_scores import score_view
from slate.services.resource_conditions import idea_conditions
from slate.services.resource_conditions import initiative_conditions
from slate.services.resource_conditions import issue_conditions
from slate.services.resource_conditions import listed_record_conditions

# How an idea ended, as the relation its resource names to the record it became.
BECAME_RELATION: dict[RedirectReason, str] = {'folded': 'FoldedInto', 'promoted': 'PromotedTo'}

# A pull request's URL, as a worklog's link stores it.
PULL_REQUEST_URL = re.compile(r'^https://github\.com/([^/]+)/([^/]+)/pull/(\d+)')


def record_name(number: int) -> str:
    return f'slate/records/{number}'


def worklog_name(name: str) -> str:
    return f'slate/worklogs/{name}'


def segment(raw: str) -> str:
    """One name segment, percent-encoded outside RFC 3986's unreserved characters."""
    return quote(raw, safe='')


def pull_request_name(url: str) -> str | None:
    """`github/<owner>/<repo>/pulls/<n>` for a pull request's URL, or None for any other link."""
    match = PULL_REQUEST_URL.match(url)
    if match is None:
        return None
    owner, repo, number = match.groups()
    return f'github/{segment(owner)}/{segment(repo)}/pulls/{number}'


def pull_request_names(urls: Sequence[str]) -> list[str]:
    names = [name for name in (pull_request_name(url) for url in urls) if name is not None]
    return list(dict.fromkeys(names))


def carried[M: BaseModel](target: type[M], answer: BaseModel, **set_here: Any) -> M:
    """`target` with each field it names copied from the answer's field of that name, beside the fields set here."""
    fields = type(answer).model_fields
    values = {name: getattr(answer, name) for name in target.model_fields if name not in set_here and name in fields}
    return target.model_validate(values | set_here)


@dataclass(frozen=True)
class ReadOfOne:
    """What a read of one record composes beside its kind's own read. A write composes none of it."""

    score: schemas.RecordScore | None = None
    estimate: schemas.RecordEstimates | None = None
    changes: shape.RecordChangesRead | None = None
    children: list[str] | None = None


NOT_READ = ReadOfOne()


# Issue


def issue_metadata(issue: schemas.Issue) -> shape.ResourceMetadata:
    owners = [record_name(summary.number) for summary in (issue.initiative, issue.parent) if summary is not None]
    relations = [
        shape.Relation(type=kind, name=record_name(summary.number))
        for kind, summary in (('DiscoveredFrom', issue.discovered_from), ('DuplicateOf', issue.duplicate_of))
        if summary is not None
    ]
    relations += [
        shape.Relation(type='DependsOn' if edge.holds == HOLDS_START else 'MergesAfter', name=record_name(edge.number))
        for edge in issue.depends_on
    ]
    identifiers = shape.ResourceIdentifiers(slate_record=issue.number, flow=issue.flow_id, repo=issue.repo)
    return shape.ResourceMetadata(
        created=issue.created_ts, updated=issue.updated_ts, owners=owners, relations=relations, identifiers=identifiers
    )


def issue_listed_resource(issue: schemas.Issue) -> shape.IssueListedResource:
    status = carried(
        shape.IssueListedStatus, issue, state=issue.status, state_reason=issue.status_reason, conditions=issue_conditions(issue)
    )
    return shape.IssueListedResource(
        name=record_name(issue.number), metadata=issue_metadata(issue), spec=carried(shape.IssueSpec, issue), status=status
    )


def issue_resource(issue: schemas.IssueDetail, read: ReadOfOne = NOT_READ) -> shape.IssueResource:
    status = carried(
        shape.IssueStatus,
        issue,
        state=issue.status,
        state_reason=issue.status_reason,
        conditions=issue_conditions(issue),
        child_issues=issue.children,
        **vars(read),
    )
    return shape.IssueResource(
        name=record_name(issue.number), metadata=issue_metadata(issue), spec=carried(shape.IssueSpec, issue), status=status
    )


# Initiative


def initiative_metadata(initiative: schemas.Initiative) -> shape.ResourceMetadata:
    return shape.ResourceMetadata(
        created=initiative.created_ts,
        owners=[record_name(pursuit.number) for pursuit in initiative.pursuits],
        relations=[shape.Relation(type='DependsOn', name=record_name(waited.number)) for waited in initiative.depends_on],
        identifiers=shape.ResourceIdentifiers(slate_record=initiative.number, flow=initiative.flow_id),
    )


def initiative_spec(initiative: schemas.Initiative) -> shape.InitiativeSpec:
    return carried(shape.InitiativeSpec, initiative, title=initiative.name)


def initiative_listed_resource(initiative: schemas.Initiative) -> shape.InitiativeListedResource:
    status = carried(
        shape.InitiativeListedStatus,
        initiative,
        state=initiative.status,
        state_reason=initiative.status_reason,
        conditions=initiative_conditions(initiative),
    )
    return shape.InitiativeListedResource(
        name=record_name(initiative.number), metadata=initiative_metadata(initiative), spec=initiative_spec(initiative), status=status
    )


def initiative_resource(
    initiative: schemas.InitiativeDetail, read: ReadOfOne = NOT_READ, issues: list[shape.IssueListedResource] | None = None
) -> shape.InitiativeResource:
    status = carried(
        shape.InitiativeStatus,
        initiative,
        state=initiative.status,
        state_reason=initiative.status_reason,
        conditions=initiative_conditions(initiative),
        issues=issues,
        **vars(read),
    )
    return shape.InitiativeResource(
        name=record_name(initiative.number), metadata=initiative_metadata(initiative), spec=initiative_spec(initiative), status=status
    )


# Idea


def idea_metadata(idea: schemas.Idea) -> shape.ResourceMetadata:
    relations = [] if idea.became is None else [shape.Relation(type=BECAME_RELATION[idea.became.how], name=record_name(idea.became.number))]
    return shape.ResourceMetadata(
        created=idea.created_ts,
        updated=idea.updated_ts,
        owners=[record_name(pursuit.number) for pursuit in idea.pursuits],
        relations=relations,
        identifiers=shape.ResourceIdentifiers(slate_record=idea.number, flow=idea.flow_id),
    )


def idea_state(idea: schemas.Idea) -> str:
    return 'open' if idea.became is None else idea.became.how


def idea_listed_resource(idea: schemas.Idea) -> shape.IdeaListedResource:
    status = carried(shape.IdeaListedStatus, idea, state=idea_state(idea), conditions=idea_conditions(idea))
    return shape.IdeaListedResource(
        name=record_name(idea.number), metadata=idea_metadata(idea), spec=carried(shape.IdeaSpec, idea), status=status
    )


def idea_resource(idea: schemas.IdeaDetail, read: ReadOfOne = NOT_READ) -> shape.IdeaResource:
    status = carried(shape.IdeaStatus, idea, state=idea_state(idea), conditions=idea_conditions(idea), **vars(read))
    return shape.IdeaResource(
        name=record_name(idea.number), metadata=idea_metadata(idea), spec=carried(shape.IdeaSpec, idea), status=status
    )


# Pursuit


def pursuit_metadata(pursuit: schemas.Pursuit) -> shape.ResourceMetadata:
    identifiers = shape.ResourceIdentifiers(slate_record=pursuit.number, flow=pursuit.flow_id)
    return shape.ResourceMetadata(created=pursuit.created_ts, owners=[], relations=[], identifiers=identifiers)


def pursuit_spec(pursuit: schemas.Pursuit) -> shape.PursuitSpec:
    return carried(shape.PursuitSpec, pursuit, title=pursuit.name)


def pursuit_listed_resource(pursuit: schemas.Pursuit) -> shape.PursuitListedResource:
    status = carried(shape.PursuitListedStatus, pursuit, state=pursuit.status, state_reason=pursuit.status_reason, conditions=[])
    return shape.PursuitListedResource(
        name=record_name(pursuit.number), metadata=pursuit_metadata(pursuit), spec=pursuit_spec(pursuit), status=status
    )


def pursuit_resource(
    pursuit: schemas.PursuitDetail, initiatives: list[shape.InitiativeListedResource], changes: shape.RecordChangesRead | None
) -> shape.PursuitResource:
    status = carried(
        shape.PursuitStatus,
        pursuit,
        state=pursuit.status,
        state_reason=pursuit.status_reason,
        conditions=[],
        initiatives=initiatives,
        changes=changes,
    )
    return shape.PursuitResource(
        name=record_name(pursuit.number), metadata=pursuit_metadata(pursuit), spec=pursuit_spec(pursuit), status=status
    )


# Worklog


def worklog_resource(worklog: schemas.Worklog) -> shape.WorklogResource:
    relations = [] if worklog.follows is None else [shape.Relation(type='Follows', name=worklog_name(worklog.follows))]
    metadata = shape.ResourceMetadata(
        created=worklog.started_ts,
        owners=[record_name(worklog.record_number)],
        relations=relations,
        identifiers=shape.ResourceIdentifiers(slate_worklog=worklog.name, slate_record=worklog.record_number, flow=worklog.flow_id),
    )
    children = pull_request_names([link.ref for link in worklog.links if link.kind == 'pull_request'])
    status = carried(shape.WorklogStatus, worklog, conditions=[], children=children)
    return shape.WorklogResource(
        name=worklog_name(worklog.name), metadata=metadata, spec=carried(shape.WorklogSpec, worklog), status=status
    )


# A record of any kind in a list across kinds


def listed_record_resources(session: Session, rows: Sequence[schemas.RecordListed], zone: str) -> shape.RecordResourceList:
    conditions = listed_record_conditions(session, rows, zone)
    items = [
        {
            'kind': row.kind,
            'name': record_name(row.number),
            'metadata': shape.ResourceMetadata(
                created=row.created_ts, owners=[], relations=[], identifiers=shape.ResourceIdentifiers(slate_record=row.number)
            ),
            'spec': shape.RecordListedSpec(title=row.title),
            # An idea promoted in place lists as its new kind, and a folded one lists nowhere, so a listed idea is open.
            'status': shape.RecordListedStatus(
                state=row.status or 'open', placed_score=row.placed_score, conditions=conditions[row.number]
            ),
        }
        for row in rows
    ]
    return shape.RecordResourceList.model_validate({'items': items})


# Answers that embed records


def queue_row_resource(row: IssueRow | InitiativeRow | IdeaRow) -> shape.QueueRowResource:
    values = {name: getattr(row, name) for name in type(row).model_fields if name not in ('kind', 'record')}
    match row:
        case IssueRow():
            return shape.IssueQueueRowResource(**values, resource=issue_listed_resource(row.record))
        case InitiativeRow():
            return shape.InitiativeQueueRowResource(**values, resource=initiative_listed_resource(row.record))
        case IdeaRow():
            return shape.IdeaQueueRowResource(**values, resource=idea_listed_resource(row.record))
    raise TypeError(f'{type(row).__name__} is no queue row of a record')


def progress_resource(progress: schemas.InitiativeProgress) -> shape.InitiativeProgressOfResources:
    return carried(
        shape.InitiativeProgressOfResources,
        progress,
        initiative=initiative_listed_resource(progress.initiative),
        running=[issue_listed_resource(issue) for issue in progress.running],
        waiting=[issue_listed_resource(issue) for issue in progress.waiting],
        blocked=[issue_listed_resource(issue) for issue in progress.blocked],
        next=[queue_row_resource(row) for row in progress.next],
        closed=[issue_listed_resource(issue) for issue in progress.closed],
    )


def resource_of(answer: BaseModel) -> BaseModel:
    """The resource of one record's default answer, or of an answer that embeds records whole.

    A detail read projects with nothing composed, as a write's answer does.
    """
    match answer:
        case schemas.IssueDetail():
            return issue_resource(answer)
        case schemas.Issue():
            return issue_listed_resource(answer)
        case schemas.InitiativeDetail():
            return initiative_resource(answer)
        case schemas.Initiative():
            return initiative_listed_resource(answer)
        case schemas.IdeaDetail():
            return idea_resource(answer)
        case schemas.Idea():
            return idea_listed_resource(answer)
        case schemas.Pursuit():
            return pursuit_listed_resource(answer)
        case schemas.Worklog():
            return worklog_resource(answer)
        case schemas.Queue():
            return shape.QueueOfResources(
                queue=[queue_row_resource(row) for row in answer.queue], claimed=[queue_row_resource(row) for row in answer.claimed]
            )
        case schemas.InitiativeProgress():
            return progress_resource(answer)
    raise TypeError(f'{type(answer).__name__} holds no record that slate prints as a resource')


def resource_answer(answer: object, schema: type[BaseModel]) -> BaseModel | None:
    """The answer `schema` declares under the resource media type, from the route's default answer.

    A list becomes `{"items": [...]}`, a write `{"resource", "side_effects", "warnings"}`, and any
    other answer its resource. A read of nothing, such as no current worklog, stays null.
    """
    if answer is None:
        return None
    if isinstance(answer, list):
        return schema.model_validate({'items': [resource_of(row) for row in answer]})
    if isinstance(answer, schemas.Written):
        (record,) = (getattr(answer, name) for name in type(answer).model_fields if name not in schemas.Written.model_fields)
        return schema.model_validate({'resource': resource_of(record), 'side_effects': answer.side_effects, 'warnings': answer.warnings})
    assert isinstance(answer, BaseModel)
    return resource_of(answer)


def resource_bytes(resource: BaseModel) -> bytes:
    """The resource as its media type answers it, written straight to bytes, as `model_dump_json(by_alias=True)` writes it."""
    return resource.__pydantic_serializer__.to_json(resource, by_alias=True)


# How much of a streamed answer is written before it is sent, so a list of thousands moves in tens of chunks.
CHUNK_BYTES = 256 * 1024


def comma_separated(resources: Iterable[BaseModel]) -> Iterator[bytes]:
    """Each resource as JSON, comma-separated, in chunks of about `CHUNK_BYTES`."""
    chunk = bytearray()
    for index, resource in enumerate(resources):
        if index:
            chunk += b','
        chunk += resource_bytes(resource)
        if len(chunk) >= CHUNK_BYTES:
            yield bytes(chunk)
            chunk.clear()
    if chunk:
        yield bytes(chunk)


def streams_records(answer: object) -> bool:
    """True where the answer lists records, so its resource is sent in chunks rather than whole."""
    return isinstance(answer, list | schemas.Queue)


def resource_answer_chunks(answer: object, schema: type[BaseModel]) -> Iterator[bytes]:
    """`resource_answer` as JSON, building, writing and dropping one record's resource at a time.

    A list or a queue holds thousands of records. Built whole, a list of ten thousand issues held
    twice the memory of its default answer, and two copies of its body besides. Here no more than
    one record's resource and one chunk of the body are held beside the default answer.
    """
    if isinstance(answer, list):
        (item,) = get_args(schema.model_fields['items'].annotation)
        yield b'{"items":['
        yield from comma_separated(checked(resource_of(row), item) for row in answer)
        yield b']}'
    elif isinstance(answer, schemas.Queue):
        yield b'{"queue":['
        yield from comma_separated(queue_row_resource(row) for row in answer.queue)
        yield b'],"claimed":['
        yield from comma_separated(queue_row_resource(row) for row in answer.claimed)
        yield b']}'
    else:
        resource = resource_answer(answer, schema)
        yield b'null' if resource is None else resource_bytes(resource)


def checked[M: BaseModel](resource: BaseModel, declared: type[M]) -> M:
    if not isinstance(resource, declared):
        raise TypeError(f'the route declares items of {declared.__name__} and built {type(resource).__name__}')
    return resource


# A read of one record, composed whole


def latest_changes(session: Session, record: models.Record, count: int | None) -> shape.RecordChangesRead | None:
    """The latest `count` changes, reading one more to say whether older ones exist. None where no count was asked for."""
    if not count:
        return None
    rows = record_changes(session, record, count + 1)
    return shape.RecordChangesRead(rows=rows[:count], older=len(rows) > count)


def linked_pull_requests(session: Session, number: int) -> list[str]:
    """Each pull request that a worklog on the record linked, oldest link first."""
    query = (
        select(models.WorklogLink.ref)
        .join(models.Worklog, models.Worklog.id == models.WorklogLink.worklog_id)
        .where(models.Worklog.record_number == number, models.WorklogLink.kind == 'pull_request')
        .order_by(models.WorklogLink.linked_ts, models.WorklogLink.id)
    )
    return pull_request_names(session.scalars(query).all())


def scored_read(session: Session, record: models.Record, scores: Scores, changes: int | None) -> ReadOfOne:
    return ReadOfOne(
        score=score_view(scores, record.number),
        estimate=record_estimates(session, record.number),
        changes=latest_changes(session, record, changes),
        children=linked_pull_requests(session, record.number),
    )


def unclosed_issue_resources(session: Session, initiative: models.Initiative, zone: str, scores: Scores) -> list[shape.IssueListedResource]:
    """Each unclosed issue in the initiative, in queue order, as `GET /issues?initiative=` lists them."""
    today, now = calendar_now(zone)
    readiness = measure_readiness(session, today, now)
    query = (
        select(models.Issue)
        .options(*ISSUE_LOAD_OPTIONS)
        .where(models.Issue.initiative_id == initiative.id, models.Issue.status.not_in(CLOSED_ISSUE_STATUSES))
    )
    issues = sorted(session.scalars(query).all(), key=list_order(readiness))
    return [issue_listed_resource(issue) for issue in issue_views(session, issues, zone, readiness, scores)]


def pursuit_initiative_resources(session: Session, pursuit: schemas.PursuitDetail) -> list[shape.InitiativeListedResource]:
    """Each initiative in the pursuit, of every status, in number order as the pursuit lists them."""
    numbers = [summary.number for summary in pursuit.initiatives]
    by_number = {row.number: row for row in session.scalars(select(models.Initiative).where(models.Initiative.number.in_(numbers))).all()}
    return [initiative_listed_resource(view) for view in counted_initiatives(session, [by_number[number] for number in numbers])]


def record_resource(
    session: Session, record: models.Record, zone: str, changes: int | None
) -> shape.IssueResource | shape.InitiativeResource | shape.IdeaResource | shape.PursuitResource:
    """The record whole, as the resource media type answers a read of one record: its kind's read and everything composed beside it."""
    match record.kind:
        case Kind.ISSUE:
            scores = score_all(session, calendar_now(zone)[1], zone)
            issue = session.scalars(select(models.Issue).options(*ISSUE_LOAD_OPTIONS).where(models.Issue.number == record.number)).one()
            return issue_resource(issue_detail(session, issue, zone, scores), scored_read(session, record, scores, changes))
        case Kind.INITIATIVE:
            scores = score_all(session, calendar_now(zone)[1], zone)
            initiative = session.scalars(select(models.Initiative).where(models.Initiative.number == record.number)).one()
            return initiative_resource(
                initiative_detail(session, initiative, scores),
                scored_read(session, record, scores, changes),
                unclosed_issue_resources(session, initiative, zone, scores),
            )
        case Kind.IDEA:
            scores = score_all(session, calendar_now(zone)[1], zone)
            idea = session.scalars(select(models.Idea).where(models.Idea.number == record.number)).one()
            return idea_resource(idea_detail(session, idea, scores), scored_read(session, record, scores, changes))
        case Kind.PURSUIT:
            pursuit = session.scalars(select(models.Pursuit).where(models.Pursuit.number == record.number)).one()
            detail = pursuit_detail(session, pursuit)
            return pursuit_resource(detail, pursuit_initiative_resources(session, detail), latest_changes(session, record, changes))
    raise ValueError(f'record {record.number} is of kind {record.kind}, which has no resource')


def record_of(session: Session, number: int) -> models.Record:
    return session.scalars(select(models.Record).where(models.Record.number == number)).one()
