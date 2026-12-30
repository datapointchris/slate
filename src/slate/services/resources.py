"""Each record's default answer as the fleet's resource, and the read of one record that composes it whole.

A resource is a projection of the default answer: every key lands at one path, so both answers
read the same rows once. `carried` copies each field that the target names from the answer's
field of the same name, and a kind names the few that move. Only a read of one record composes
more: its score and estimate, its latest changes, an initiative's issues, a pursuit's initiatives,
and the pull requests its worklogs linked.
"""

import re
from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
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
from slate.schemas.resource_collections import PULL_REQUEST_NAME_TEMPLATE
from slate.schemas.resource_collections import RECORD_NAME_TEMPLATE
from slate.schemas.resource_collections import WORKLOG_NAME_TEMPLATE
from slate.services.batch_derivations import BatchDerivations
from slate.services.estimates import record_estimates
from slate.services.footprint import first_repo
from slate.services.idea_views import idea_detail
from slate.services.initiative_views import counted_initiatives
from slate.services.initiative_views import initiative_detail
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import ISSUE_LOAD_OPTIONS
from slate.services.issue_views import calendar_now
from slate.services.issue_views import issue_detail
from slate.services.issue_views import issue_views
from slate.services.issue_views import list_order
from slate.services.pursuits import pursuit_detail
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.read_derivations import Derivation
from slate.services.record_changes import record_changes
from slate.services.record_scores import Scores
from slate.services.record_scores import score_view
from slate.services.record_scores import scores_if
from slate.services.resource_conditions import idea_conditions
from slate.services.resource_conditions import initiative_conditions
from slate.services.resource_conditions import issue_conditions
from slate.services.resource_conditions import listed_record_conditions
from slate.services.resource_conditions import record_conditions

# How an idea ended, as the relation its resource names to the record it became.
BECAME_RELATION: dict[RedirectReason, str] = {'folded': 'FoldedInto', 'promoted': 'PromotedTo'}

# A pull request's URL, as a worklog's link stores it.
PULL_REQUEST_URL = re.compile(r'^https://github\.com/([^/]+)/([^/]+)/pull/(\d+)')


def record_name(number: int) -> str:
    return RECORD_NAME_TEMPLATE.format(id=number)


def worklog_name(name: str) -> str:
    return WORKLOG_NAME_TEMPLATE.format(id=name)


def segment(raw: str) -> str:
    """One name segment, percent-encoded outside RFC 3986's unreserved characters."""
    return quote(raw, safe='')


def pull_request_name(url: str) -> str | None:
    """`github/<owner>/<repo>/pulls/<n>` for a pull request's URL, or None for any other link."""
    match = PULL_REQUEST_URL.match(url)
    if match is None:
        return None
    owner, repo, number = match.groups()
    return PULL_REQUEST_NAME_TEMPLATE.format(owner=segment(owner), repo=segment(repo), id=number)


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

    score: shape.ReadScore | None = None
    estimate: schemas.RecordEstimates | None = None
    changes: shape.RecordChangesRead | None = None
    children: list[str] | None = None
    asked_as: int | None = None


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
    identifiers = shape.ResourceIdentifiers(slate_record=issue.number, flow=issue.flow_id, repo=first_repo(issue.footprint))
    return shape.ResourceMetadata(
        created=issue.created_ts, updated=issue.updated_ts, owners=owners, relations=relations, identifiers=identifiers
    )


def issue_listed_resource(issue: schemas.Issue) -> shape.IssueListedResource:
    status = carried(
        shape.IssueListedStatus,
        issue,
        state=issue.status,
        state_reason=issue.status_reason,
        conditions=issue_conditions(issue),
        estimate=issue._estimates,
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


@dataclass(frozen=True)
class IdeasByEnding:
    """A list of ideas as `IdeaResourceList` answers it: the open ones, and the ended ones."""

    items: list[schemas.Idea]
    ended: list[schemas.Idea]


def ideas_by_ending(ideas: Sequence[schemas.Idea]) -> IdeasByEnding:
    return IdeasByEnding(items=[idea for idea in ideas if idea.became is None], ended=[idea for idea in ideas if idea.became is not None])


# Pursuit


def pursuit_metadata(pursuit: schemas.Pursuit) -> shape.ResourceMetadata:
    identifiers = shape.ResourceIdentifiers(slate_record=pursuit.number, flow=pursuit.flow_id)
    return shape.ResourceMetadata(created=pursuit.created_ts, owners=[], relations=[], identifiers=identifiers)


def pursuit_spec(pursuit: schemas.Pursuit) -> shape.PursuitSpec:
    return carried(shape.PursuitSpec, pursuit, title=pursuit.name)


def pursuit_listed_resource(pursuit: schemas.Pursuit) -> shape.PursuitListedResource:
    status = carried(
        shape.PursuitListedStatus,
        pursuit,
        state=pursuit.status,
        state_reason=pursuit.status_reason,
        conditions=record_conditions('pursuit', None, None),
    )
    return shape.PursuitListedResource(
        name=record_name(pursuit.number), metadata=pursuit_metadata(pursuit), spec=pursuit_spec(pursuit), status=status
    )


def pursuit_resource(
    pursuit: schemas.PursuitDetail,
    initiatives: list[shape.InitiativeListedResource],
    changes: shape.RecordChangesRead | None,
    asked_as: int | None = None,
) -> shape.PursuitResource:
    status = carried(
        shape.PursuitStatus,
        pursuit,
        state=pursuit.status,
        state_reason=pursuit.status_reason,
        conditions=record_conditions('pursuit', None, None),
        initiatives=initiatives,
        changes=changes,
        asked_as=asked_as,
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
    status = carried(shape.WorklogStatus, worklog, conditions=record_conditions('worklog', worklog.claim, None), children=children)
    return shape.WorklogResource(
        name=worklog_name(worklog.name), metadata=metadata, spec=carried(shape.WorklogSpec, worklog), status=status
    )


# A record of any kind in a list across kinds


def listed_record_resources(
    session: Session, rows: Sequence[schemas.RecordListed], zone: str, feed_cursor: str
) -> shape.RecordResourceList:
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
    return shape.RecordResourceList.model_validate({'items': items, 'feed_cursor': feed_cursor})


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
    """The resource of one record's default answer, or of an answer or a queue row that embeds records whole.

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
        case IssueRow() | InitiativeRow() | IdeaRow():
            return queue_row_resource(answer)
    raise TypeError(f'{type(answer).__name__} holds no record that slate prints as a resource')


def resource_answer(answer: object, schema: type[BaseModel]) -> BaseModel | None:
    """The answer `schema` declares under the resource media type, from a route's default answer that lists no records.

    A write becomes `{"resource", "side_effects", "warnings"}`, and any other answer its resource. A
    read of nothing, such as no current worklog, stays null. `api/resource_answers.py` streams an
    answer that lists records.
    """
    if answer is None:
        return None
    if isinstance(answer, schemas.Written):
        (record,) = (getattr(answer, name) for name in type(answer).model_fields if name not in schemas.Written.model_fields)
        return schema.model_validate({'resource': resource_of(record), 'side_effects': answer.side_effects, 'warnings': answer.warnings})
    assert isinstance(answer, BaseModel)
    return resource_of(answer)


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


def read_score(score: schemas.RecordScore | None) -> shape.ReadScore | None:
    """The parts of the record's score that its status does not already carry flat."""
    return None if score is None else carried(shape.ReadScore, score)


def scored_read(
    session: Session,
    record: models.Record,
    scores: Scores,
    changes: int | None,
    needed: Collection[Derivation] = EVERY_DERIVATION,
    asked_as: int | None = None,
) -> ReadOfOne:
    """What a read of one record composes beside its kind's read, each part only where `needed` holds it."""
    return ReadOfOne(
        score=read_score(score_view(scores, record.number)) if Derivation.SCORE in needed else None,
        estimate=record_estimates(session, record.number) if Derivation.ESTIMATE in needed else None,
        changes=latest_changes(session, record, changes) if Derivation.CHANGES in needed else None,
        children=linked_pull_requests(session, record.number) if Derivation.PULL_REQUESTS in needed else None,
        asked_as=asked_as,
    )


def unclosed_issue_resources(
    session: Session, initiative: models.Initiative, zone: str, scores: Scores, readiness: IssueReadiness | None = None
) -> list[shape.IssueListedResource]:
    """Each unclosed issue in the initiative, in queue order, as `GET /issues?initiative=` lists them.

    `readiness` is the batch's where a batch read measured it once for every item.
    """
    if readiness is None:
        readiness = measure_readiness(session, calendar_now(zone)[1], zone)
    query = (
        select(models.Issue)
        .options(*ISSUE_LOAD_OPTIONS)
        .where(models.Issue.initiative_id == initiative.id, models.Issue.status.not_in(CLOSED_ISSUE_STATUSES))
    )
    issues = sorted(session.scalars(query).all(), key=list_order(readiness))
    return [issue_listed_resource(issue) for issue in issue_views(session, issues, zone, readiness, scores)]


def pursuit_initiative_resources(
    session: Session, pursuit: schemas.PursuitDetail, needed: Collection[Derivation] = EVERY_DERIVATION, scores: Scores | None = None
) -> list[shape.InitiativeListedResource]:
    """Each initiative in the pursuit, of every status, in number order as the pursuit lists them."""
    numbers = [summary.number for summary in pursuit.initiatives]
    by_number = {row.number: row for row in session.scalars(select(models.Initiative).where(models.Initiative.number.in_(numbers))).all()}
    initiatives = [by_number[number] for number in numbers]
    return [initiative_listed_resource(view) for view in counted_initiatives(session, initiatives, scores, needed)]


type KindRow = models.Issue | models.Initiative | models.Idea | models.Pursuit


def rows_of[M: KindRow](session: Session, model: type[M], records: Collection[models.Record], kind: Kind, *options: Any) -> dict[int, M]:
    numbers = [record.number for record in records if record.kind == kind]
    if not numbers:
        return {}
    return {row.number: row for row in session.scalars(select(model).options(*options).where(model.number.in_(numbers))).all()}


def kind_rows(session: Session, records: Collection[models.Record]) -> dict[int, KindRow]:
    """Each record's row of its kind, one query per kind for all of them, an issue's loaded as every issue read loads it."""
    return (
        rows_of(session, models.Issue, records, Kind.ISSUE, *ISSUE_LOAD_OPTIONS)
        | rows_of(session, models.Initiative, records, Kind.INITIATIVE)
        | rows_of(session, models.Idea, records, Kind.IDEA)
        | rows_of(session, models.Pursuit, records, Kind.PURSUIT)
    )


def kind_row[M: KindRow](session: Session, model: type[M], record: models.Record, batch: BatchDerivations | None = None) -> M:
    """The record's row of its kind, from `batch` where a batch read loaded it beside its other items."""
    row = batch.rows[record.number] if batch is not None else kind_rows(session, [record])[record.number]
    if not isinstance(row, model):
        raise TypeError(f'#{record.number} is held by {type(row).__name__}, and its {record.kind} read asked for {model.__name__}')
    return row


def record_resource(
    session: Session,
    record: models.Record,
    zone: str,
    changes: int | None,
    needed: Collection[Derivation] = EVERY_DERIVATION,
    batch: BatchDerivations | None = None,
    asked_as: int | None = None,
) -> shape.IssueResource | shape.InitiativeResource | shape.IdeaResource | shape.PursuitResource:
    """The record whole, as the resource media type answers a read of one record: its kind's read and everything composed beside it.

    A read that selects fields composes only the derivations `needed` names. Each part it skips
    reads empty, and the selection leaves it out of the answer. A batch read hands each item the
    `batch` it derived once for every item. `asked_as` is the retired number that led the read here.
    """
    parts = None if batch is None else batch.parts[record.number]
    if record.kind == Kind.PURSUIT:
        detail = pursuit_detail(session, kind_row(session, models.Pursuit, record, batch), needed, parts)
        initiatives = (
            pursuit_initiative_resources(session, detail, needed, None if batch is None else batch.scores)
            if Derivation.INITIATIVES in needed
            else []
        )
        changed = latest_changes(session, record, changes) if Derivation.CHANGES in needed else None
        return pursuit_resource(detail, initiatives, changed, asked_as)
    scores = batch.scores if batch is not None else scores_if(needed, session, calendar_now(zone)[1], zone)
    read = scored_read(session, record, scores, changes, needed, asked_as)
    match record.kind:
        case Kind.ISSUE:
            return issue_resource(issue_detail(session, kind_row(session, models.Issue, record, batch), zone, scores, needed, batch), read)
        case Kind.INITIATIVE:
            initiative = kind_row(session, models.Initiative, record, batch)
            readiness = None if batch is None else batch.readiness
            issues = unclosed_issue_resources(session, initiative, zone, scores, readiness) if Derivation.ISSUES in needed else None
            return initiative_resource(initiative_detail(session, initiative, scores, needed, batch), read, issues)
        case Kind.IDEA:
            return idea_resource(idea_detail(session, kind_row(session, models.Idea, record, batch), scores, needed, parts), read)
    raise ValueError(f'record {record.number} is of kind {record.kind}, which has no resource')


def record_of(session: Session, number: int) -> models.Record:
    return session.scalars(select(models.Record).where(models.Record.number == number)).one()
