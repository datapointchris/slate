"""Build the issue read shape from rows, readiness and comment counts.

Every endpoint returning issues goes through `issue_views`, so the derived
fields a client sorts and filters on are computed one way. Rows must be loaded
with `ISSUE_LOAD_OPTIONS`, or serializing each one lazy-loads its relationships
in turn.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from slate import models
from slate import schemas
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.issue import DependencyHolds
from slate.services.batch_derivations import BatchDerivations
from slate.services.claim_views import unended_claim_views
from slate.services.estimates import estimate_view
from slate.services.estimates import estimates_by_record
from slate.services.estimates import latest_estimates
from slate.services.footprint import footprint_views
from slate.services.initiative_waits import waited_on
from slate.services.initiative_waits import waiting_initiatives
from slate.services.issue_groupings import pricing_in_force
from slate.services.issue_landing import landing
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import measure_readiness
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.read_derivations import Derivation
from slate.services.record_checks import check_requests
from slate.services.record_checks import latest_checks
from slate.services.record_parts import record_parts_if
from slate.services.record_pursuits import issue_pursuits
from slate.services.record_refs import refs_of
from slate.services.record_scores import Scores
from slate.services.record_scores import score_standing
from slate.services.record_scores import scores_if
from slate.services.record_summaries import record_summaries
from slate.services.record_tags import IssueTags
from slate.services.record_tags import issue_tags

ISSUE_LOAD_OPTIONS = (
    selectinload(models.Issue.footprint),
    selectinload(models.Issue.initiative),
    selectinload(models.Issue.parent),
    selectinload(models.Issue.discovered_from),
    selectinload(models.Issue.duplicate_of),
    selectinload(models.Issue.labels),
    selectinload(models.Issue.dependencies).selectinload(models.IssueDependency.depends_on).selectinload(models.Issue.initiative),
    selectinload(models.Issue.dependents).selectinload(models.IssueDependency.issue).selectinload(models.Issue.initiative),
)


def calendar_now(zone: str) -> tuple[dt.date, dt.datetime]:
    """Today in the reader's zone, and the instant it was read at."""
    now = dt.datetime.now(dt.UTC)
    return now.astimezone(ZoneInfo(zone)).date(), now


def summary(issue: models.Issue | None) -> schemas.IssueSummary | None:
    if issue is None:
        return None
    return schemas.IssueSummary(id=issue.id, number=issue.number, title=issue.title, status=issue.status)


def by_number(issues: Iterable[models.Issue]) -> list[schemas.IssueSummary]:
    return [schemas.IssueSummary(id=i.id, number=i.number, title=i.title, status=i.status) for i in sorted(issues, key=lambda i: i.number)]


def initiative_summary(initiative: models.Initiative | None) -> schemas.InitiativeSummary | None:
    return None if initiative is None else schemas.InitiativeSummary.model_validate(initiative)


def edge_ends(ends: Iterable[tuple[models.Issue, DependencyHolds]]) -> list[schemas.IssueDependencySummary]:
    """The issue at the far end of each edge, with its initiative and what the edge holds, by number."""
    return [
        schemas.IssueDependencySummary(
            id=i.id, number=i.number, title=i.title, status=i.status, holds=holds, initiative=initiative_summary(i.initiative)
        )
        for i, holds in sorted(ends, key=lambda end: end[0].number)
    ]


@dataclass(frozen=True)
class IssueWaits:
    """What each unclosed issue's initiative waits on, by its id, and by number each issue's waiting initiatives and each blocker."""

    of_initiative: dict[UUID, list[schemas.RecordSummary]]
    on_issue: dict[int, list[schemas.RecordSummary]]
    blocking: dict[int, schemas.RecordSummary]


def issue_waits(session: Session, issues: list[models.Issue], readiness: IssueReadiness) -> IssueWaits:
    """A closed issue waits on nothing through its initiative, so only an unclosed one's initiative is read."""
    blocked_by = chain.from_iterable(readiness.blocked_by.get(issue.id, ()) for issue in issues)
    return IssueWaits(
        of_initiative=waited_on(session, {issue.initiative_id for issue in issues if issue.initiative_id and not issue.is_closed}),
        on_issue=waiting_initiatives(session, [issue.number for issue in issues]),
        blocking=record_summaries(session, (blocking.number for blocking in blocked_by)),
    )


def blockers(issue: models.Issue, readiness: IssueReadiness, waits: IssueWaits) -> list[schemas.Blocker]:
    return [
        schemas.Blocker(**waits.blocking[blocking.number].model_dump(), through_initiative=blocking.through_initiative)
        for blocking in readiness.blocked_by.get(issue.id, ())
    ]


def comment_counts(session: Session, numbers: list[int]) -> dict[int, int]:
    """How many comments sit on each record itself, by number. Line comments count on their documents."""
    if not numbers:
        return {}
    rows = session.execute(
        select(models.Comment.record_number, func.count())
        .where(models.Comment.record_number.in_(numbers), models.Comment.document_id.is_(None))
        .group_by(models.Comment.record_number)
    )
    return dict(rows.all())


def child_counts(session: Session, ids: list[UUID]) -> dict[UUID, int]:
    """How many children each issue has, open or closed, by id. Readiness reads unclosed issues only, so it cannot count closed children."""
    if not ids:
        return {}
    rows = session.execute(
        select(models.Issue.parent_id, func.count()).where(models.Issue.parent_id.in_(ids)).group_by(models.Issue.parent_id)
    )
    return {parent_id: count for parent_id, count in rows if parent_id is not None}


def issue_view(
    issue: models.Issue,
    readiness: IssueReadiness,
    child_count: int,
    comments: dict[int, int],
    claims: dict[int, schemas.Claim],
    waits: IssueWaits,
    tags: IssueTags,
    pursuits: list[schemas.PursuitSummary],
    refs: list[schemas.RecordRef],
    last_check: schemas.LastCheck | None,
    check_request: schemas.CheckRequest | None,
    standing: schemas.ScoreStanding,
    estimate: schemas.Estimate | None,
    pricing: schemas.Pricing,
) -> schemas.Issue:
    view = schemas.Issue(
        **dict(standing),
        id=issue.id,
        number=issue.number,
        title=issue.title,
        description=issue.description,
        acceptance=issue.acceptance,
        footprint=footprint_views(issue.footprint),
        type=issue.type,
        status=issue.status,
        status_reason=issue.status_reason,
        rank=issue.rank,
        pinned_ts=issue.pinned_ts,
        pinned_by=issue.pinned_by,
        pinned_session=issue.pinned_session,
        pinned_via=issue.pinned_via,
        flow_id=issue.flow_id,
        deferred_until_date=issue.deferred_until_date,
        waits_on_event=issue.waits_on_event,
        claim=claims.get(issue.number),
        last_check=last_check,
        check_request=check_request,
        autofix=issue.autofix,
        initiative=initiative_summary(issue.initiative),
        parent=summary(issue.parent),
        discovered_from=summary(issue.discovered_from),
        duplicate_of=summary(issue.duplicate_of),
        labels=[label.slug for label in issue.labels],
        tags=tags.own,
        effective_tags=tags.effective,
        refs=refs,
        pursuits=pursuits,
        depends_on=edge_ends((edge.depends_on, edge.holds) for edge in issue.dependencies),
        blocks=edge_ends((edge.issue, edge.holds) for edge in issue.dependents),
        merge_held_by=by_number(
            edge.depends_on for edge in issue.dependencies if edge.depends_on.number in readiness.merge_held_by.get(issue.id, ())
        ),
        initiative_waits_on=waits.of_initiative.get(issue.initiative_id, []) if issue.initiative_id and not issue.is_closed else [],
        waiting_initiatives=waits.on_issue.get(issue.number, []),
        blocked_by=blockers(issue, readiness, waits),
        child_count=child_count,
        open_child_count=readiness.open_child_count.get(issue.id, 0),
        comment_count=comments.get(issue.number, 0),
        is_blocked=issue.id in readiness.blocked,
        is_ready=issue.id in readiness.ready,
        is_autofixable=readiness.is_autofixable(issue.autofix, issue.initiative_id, issue.parent_id),
        landing=landing(issue.description),
        estimate_id=estimate.id if estimate is not None else None,
        created_ts=issue.created_ts,
        updated_ts=issue.updated_ts,
        closed_ts=issue.closed_ts,
        closed_by=issue.closed_by,
    )
    view._ready_reason = readiness.ready_reason(issue.id, issue.number, issue.status)
    view._latest_estimate = estimate
    view._pricing = pricing
    return view


class ListedIssue(Protocol):
    """What the list order reads of an issue, which a model and a light row of its columns both carry."""

    id: UUID
    number: int
    placed_score: float | None
    status: str
    closed_ts: dt.datetime | None


def list_order(readiness: IssueReadiness):
    """Unclosed work in queue order, so by score with unscored last; closed work after it, latest first.

    A closed issue's score says nothing about it any more, and the question a
    list of finished work answers is what finished most recently.
    """

    def key(issue: ListedIssue) -> tuple:
        if issue.status in CLOSED_ISSUE_STATUSES:
            closed = issue.closed_ts.timestamp() if issue.closed_ts else float('-inf')
            return (1, -closed, issue.number)
        return (0, readiness.issue_sort_key(issue.id, issue.placed_score, issue.number))

    return key


def issue_views(
    session: Session,
    issues: list[models.Issue],
    zone: str,
    readiness: IssueReadiness | None = None,
    scores: Scores | None = None,
    needed: Collection[Derivation] = EVERY_DERIVATION,
    with_estimates: bool = False,
) -> list[schemas.Issue]:
    """Each issue as its read answers it, measuring readiness and scoring only where the caller passed neither and `needed` holds it.

    `with_estimates` reads every estimate of each issue in one query, for a resource that carries them.
    """
    now = calendar_now(zone)[1]
    if readiness is None:
        readiness = measure_readiness(session, now, zone) if Derivation.READINESS in needed else IssueReadiness.not_measured()
    if scores is None:
        scores = scores_if(needed, session, now, zone)
    children = child_counts(session, [issue.id for issue in issues])
    counts = comment_counts(session, [issue.number for issue in issues])
    claims = unended_claim_views(session, [issue.number for issue in issues], now)
    waits = issue_waits(session, issues, readiness)
    tags = issue_tags(session, issues)
    pursuits = issue_pursuits(session, issues)
    numbers = [issue.number for issue in issues]
    checks, requests = latest_checks(session, numbers), check_requests(session, numbers)
    refs = refs_of(session, numbers)
    estimates = latest_estimates(session, numbers)
    pricing = pricing_in_force(session)
    every_estimate = estimates_by_record(session, numbers) if with_estimates else {}
    views = [
        issue_view(
            issue,
            readiness,
            children.get(issue.id, 0),
            counts,
            claims,
            waits,
            tags[issue.number],
            pursuits[issue.number],
            refs.get(issue.number, []),
            checks.get(issue.number),
            requests.get(issue.number),
            score_standing(scores, issue.number, issue.placed_score),
            estimate_view(estimates[issue.number]) if issue.number in estimates else None,
            pricing,
        )
        for issue in issues
    ]
    for view in views:
        view._estimates = every_estimate.get(view.number)
    return views


def label_views(session: Session, slug: str | None = None) -> list[schemas.IssueLabel]:
    """Every label, or the one named, with how many unclosed issues carry it."""
    open_assignment = and_(
        models.IssueLabelAssignment.label_id == models.IssueLabel.id,
        models.IssueLabelAssignment.issue_id.in_(select(models.Issue.id).where(models.Issue.status.not_in(CLOSED_ISSUE_STATUSES))),
    )
    query = (
        select(models.IssueLabel, func.count(models.IssueLabelAssignment.issue_id))
        .outerjoin(models.IssueLabelAssignment, open_assignment)
        .group_by(models.IssueLabel.id)
        .order_by(models.IssueLabel.group_slug.asc().nullslast(), models.IssueLabel.slug)
    )
    if slug is not None:
        query = query.where(models.IssueLabel.slug == slug)
    return [
        schemas.IssueLabel(slug=label.slug, group_slug=label.group_slug, description=label.description, open_issue_count=count)
        for label, count in session.execute(query).all()
    ]


def issue_detail(
    session: Session,
    issue: models.Issue,
    zone: str,
    scores: Scores | None = None,
    needed: Collection[Derivation] = EVERY_DERIVATION,
    batch: BatchDerivations | None = None,
) -> schemas.IssueDetail:
    """The issue whole, with its child issues and its parts, each read from `batch` where a batch read derived it."""
    if batch is None:
        view = issue_views(session, [issue], zone, scores=scores, needed=needed)[0]
        children = child_issues(session, [issue.id])[issue.id]
        parts = record_parts_if(needed, session, issue.number)
    else:
        view, children, parts = batch.issues[issue.number], batch.children[issue.number], batch.parts[issue.number]
    detail = schemas.IssueDetail(**view.model_dump(), **parts.model_dump(), children=children)
    detail._ready_reason = view._ready_reason
    detail._latest_estimate = view._latest_estimate
    detail._pricing = view._pricing
    return detail


def child_issues(session: Session, issue_ids: Collection[UUID]) -> dict[UUID, list[schemas.IssueSummary]]:
    """Each issue's child issues in rank order, read together, keyed by the parent's id."""
    children: dict[UUID, list[schemas.IssueSummary]] = {issue_id: [] for issue_id in issue_ids}
    query = select(models.Issue).where(models.Issue.parent_id.in_(list(issue_ids))).order_by(models.Issue.rank)
    for child in session.scalars(query).all():
        if child.parent_id is not None:
            children[child.parent_id].append(schemas.IssueSummary(id=child.id, number=child.number, title=child.title, status=child.status))
    return children


def load_issue(session: Session, issue_id: UUID) -> models.Issue:
    return session.scalars(select(models.Issue).options(*ISSUE_LOAD_OPTIONS).where(models.Issue.id == issue_id)).one()


def fresh_issue_detail(
    session: Session, issue: models.Issue, zone: str, scores: Scores | None = None, needed: Collection[Derivation] = EVERY_DERIVATION
) -> schemas.IssueDetail:
    """The issue's detail read again from the database, so a write answers what it committed, composing only what `needed` holds."""
    session.expire_all()
    return issue_detail(session, load_issue(session, issue.id), zone, scores, needed)
