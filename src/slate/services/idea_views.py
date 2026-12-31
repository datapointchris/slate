"""Build the idea read shape, and the list of every number that is or was an idea with what each became.

An open idea reads from its `ideas` row. A promotion kept the idea's number and `id` on the record
it turned into, so that record reads as the idea it was, from its own rows. A number a fold
retired, or an idea promoted before promotion kept the number, reads from its redirect, and names
the record it leads to. Such a pair's initiative never was an idea, so it is not listed.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from collections.abc import Sequence

from sqlalchemy import Double
from sqlalchemy import Select
from sqlalchemy import literal
from sqlalchemy import null
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.record import Kind
from slate.models.record_redirect import PROMOTED
from slate.schemas.idea import IdeaStateFilter
from slate.schemas.ready_filter import RecordGroupings
from slate.services.claim_views import unended_claim_views
from slate.services.idea_sizes import size_view
from slate.services.initiative_views import counted_initiatives
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.read_derivations import Derivation
from slate.services.record_groupings import narrowed_to_groupings
from slate.services.record_parts import record_parts_if
from slate.services.record_pursuits import pursuits_of
from slate.services.record_refs import refs_of
from slate.services.record_scores import Scores
from slate.services.record_scores import score_all
from slate.services.record_scores import score_standing
from slate.services.record_scores import scores_if
from slate.services.record_summaries import record_summaries
from slate.services.record_tags import own_tags
from slate.services.row_limit import apply_row_limit

# Where a listed number reads from: its `ideas` row, its kind row after a promotion, or its redirect.
REDIRECT = 'redirect'

# An idea folds into an idea, an initiative or an issue, so a retired idea's redirect leads to one of these.
FOLD_TARGETS = (Kind.IDEA, Kind.INITIATIVE, Kind.ISSUE)


def idea_views(
    session: Session, ideas: Sequence[models.Idea], scores: Scores | None = None, needed: Collection[Derivation] = EVERY_DERIVATION
) -> list[schemas.Idea]:
    """Each open idea with its claim, and its score where `needed` holds it.

    A read with no zone of its own scores in UTC, which decides only the day a focus ends.
    """
    if scores is None:
        scores = scores_if(needed, session, dt.datetime.now(dt.UTC), 'UTC')
    claims = unended_claim_views(session, [idea.number for idea in ideas], dt.datetime.now(dt.UTC))
    tags = own_tags(session, [idea.number for idea in ideas])
    pursuits = pursuits_of(session, [idea.number for idea in ideas])
    refs = refs_of(session, [idea.number for idea in ideas])
    return [
        schemas.Idea(
            id=idea.id,
            number=idea.number,
            title=idea.title,
            description=idea.description,
            rank=idea.rank,
            pinned_ts=idea.pinned_ts,
            pinned_by=idea.pinned_by,
            pinned_session=idea.pinned_session,
            flow_id=idea.flow_id,
            created_ts=idea.created_ts,
            updated_ts=idea.updated_ts,
            tags=tags.get(idea.number, []),
            pursuits=pursuits.get(idea.number, []),
            refs=refs.get(idea.number, []),
            claim=claims.get(idea.number),
            size=size_view(idea),
            **dict(score_standing(scores, idea.number, idea.placed_score)),
        )
        for idea in ideas
    ]


def idea_view(
    session: Session, idea: models.Idea, scores: Scores | None = None, needed: Collection[Derivation] = EVERY_DERIVATION
) -> schemas.Idea:
    return idea_views(session, [idea], scores, needed)[0]


def promoted_in_place(model: type[models.Initiative | models.Issue], kind: Kind) -> Select:
    """Each record of `kind` that was promoted in place from an idea, with its placed score.

    A pair's initiative is marked promoted when it was created, and never was an idea, so the
    initiative a `promoted` redirect leads to is left out.
    """
    pairs = select(models.RecordRedirect.to_number).where(models.RecordRedirect.reason == PROMOTED)
    return (
        select(model.number, literal(kind.value).label('source'), models.Record.placed_score)
        .join(models.Record, models.Record.number == model.number)
        .where(models.Record.promoted_ts.is_not(None), model.number.not_in(pairs))
    )


def retired_into(kind: Kind) -> Select:
    """Each number retired from an idea whose redirect leads to a record of `kind`. A retired number has no placed score."""
    target = models.KIND_MODELS[kind]
    return (
        select(models.RecordRedirect.number, literal(REDIRECT).label('source'), null().cast(Double).label('placed_score'))
        .join(target, target.number == models.RecordRedirect.to_number)
        .where(models.RecordRedirect.former_kind == Kind.IDEA)
    )


def listed_ideas(session: Session, groupings: RecordGroupings, state: IdeaStateFilter, limit: int | None) -> list[schemas.Idea]:
    """The ideas in `state`, the highest placed score first and unscored last, then by number, the first `limit` of them.

    A tag, a pursuit or a ref narrows an open idea or a promoted record by its own. A retired
    number's rows moved to its redirect's target, so it narrows by the target's.
    """
    sources = []
    if state in ('open', 'all'):
        idea = select(models.Idea.number, literal(Kind.IDEA.value).label('source'), models.Idea.placed_score.label('placed_score'))
        sources.append(narrowed_to_groupings(idea, Kind.IDEA, groupings, session))
    if state in ('ended', 'all'):
        sources += [
            narrowed_to_groupings(promoted_in_place(models.Initiative, Kind.INITIATIVE), Kind.INITIATIVE, groupings, session),
            narrowed_to_groupings(promoted_in_place(models.Issue, Kind.ISSUE), Kind.ISSUE, groupings, session),
            *(narrowed_to_groupings(retired_into(kind), kind, groupings, session) for kind in FOLD_TARGETS),
        ]
    items = union_all(*sources).subquery()
    query = select(items.c.number, items.c.source).order_by(items.c.placed_score.desc().nulls_last(), items.c.number)
    listed = session.execute(apply_row_limit(query, limit)).all()
    by_source: dict[str, list[int]] = {}
    for number, source in listed:
        by_source.setdefault(source, []).append(number)
    views: dict[int, schemas.Idea] = {}
    scored = score_all(session, dt.datetime.now(dt.UTC), 'UTC') if {Kind.IDEA.value, Kind.INITIATIVE.value} & by_source.keys() else None
    if open_numbers := by_source.get(Kind.IDEA.value):
        ideas = session.scalars(select(models.Idea).where(models.Idea.number.in_(open_numbers))).all()
        views |= {view.number: view for view in idea_views(session, ideas, scored)}
    if numbers := by_source.get(Kind.INITIATIVE.value):
        views |= {view.number: view for view in promoted_initiative_views(session, numbers, scored)}
    if numbers := by_source.get(Kind.ISSUE.value):
        views |= {view.number: view for view in promoted_issue_views(session, numbers)}
    if numbers := by_source.get(REDIRECT):
        views |= {view.number: view for view in retired_idea_views(session, numbers)}
    return [views[number] for number, _ in listed]


def promotion_moments(session: Session, numbers: list[int]) -> dict[int, dt.datetime]:
    query = select(models.Record.number, models.Record.promoted_ts).where(models.Record.number.in_(numbers))
    return {number: promoted_ts for number, promoted_ts in session.execute(query) if promoted_ts is not None}


def promoted_initiative_views(session: Session, numbers: list[int], scores: Scores | None = None) -> list[schemas.Idea]:
    """Each initiative that was promoted in place from an idea, read as the idea it was."""
    initiatives = session.scalars(select(models.Initiative).where(models.Initiative.number.in_(numbers))).all()
    promoted = promotion_moments(session, numbers)
    return [
        schemas.Idea(
            id=initiative.id,
            number=initiative.number,
            title=initiative.name,
            description=initiative.description,
            rank=initiative.rank,
            pinned_ts=initiative.pinned_ts,
            pinned_by=initiative.pinned_by,
            pinned_session=initiative.pinned_session,
            flow_id=initiative.flow_id,
            created_ts=initiative.created_ts,
            updated_ts=promoted[initiative.number],
            tags=initiative.tags,
            pursuits=initiative.pursuits,
            refs=initiative.refs,
            became=schemas.Became(
                how=PROMOTED,
                kind=Kind.INITIATIVE,
                number=initiative.number,
                at=promoted[initiative.number],
                title=initiative.name,
                status=initiative.status,
            ),
            claim=initiative.claim,
        )
        for initiative in counted_initiatives(session, initiatives, scores)
    ]


def promoted_issue_views(session: Session, numbers: list[int]) -> list[schemas.Idea]:
    """Each issue that was promoted in place from an idea, read as the idea it was."""
    issues = session.scalars(select(models.Issue).where(models.Issue.number.in_(numbers))).all()
    promoted = promotion_moments(session, numbers)
    claims = unended_claim_views(session, numbers, dt.datetime.now(dt.UTC))
    tags = own_tags(session, numbers)
    refs = refs_of(session, numbers)
    return [
        schemas.Idea(
            id=issue.id,
            number=issue.number,
            title=issue.title,
            description=issue.description,
            rank=issue.rank,
            pinned_ts=issue.pinned_ts,
            pinned_by=issue.pinned_by,
            pinned_session=issue.pinned_session,
            flow_id=issue.flow_id,
            created_ts=issue.created_ts,
            updated_ts=issue.updated_ts,
            tags=tags.get(issue.number, []),
            refs=refs.get(issue.number, []),
            became=schemas.Became(
                how=PROMOTED, kind=Kind.ISSUE, number=issue.number, at=promoted[issue.number], title=issue.title, status=issue.status
            ),
            claim=claims.get(issue.number),
        )
        for issue in issues
    ]


def retired_idea_views(session: Session, numbers: list[int]) -> list[schemas.Idea]:
    """Each idea number a fold or a pair's migration retired, read from its redirect, naming the record it leads to as it stands."""
    redirects = session.scalars(select(models.RecordRedirect).where(models.RecordRedirect.number.in_(numbers))).all()
    targets = record_summaries(session, [redirect.to_number for redirect in redirects])
    return [
        schemas.Idea(
            id=redirect.former_id,
            number=redirect.number,
            title=redirect.former_title,
            flow_id=redirect.former_flow_id,
            created_ts=redirect.former_created_ts,
            updated_ts=redirect.redirected_ts,
            became=schemas.Became(
                how=redirect.reason,
                kind=targets[redirect.to_number].kind,
                number=redirect.to_number,
                at=redirect.redirected_ts,
                title=targets[redirect.to_number].title,
                status=targets[redirect.to_number].status,
            ),
        )
        for redirect in redirects
    ]


def idea_detail(
    session: Session,
    idea: models.Idea,
    scores: Scores | None = None,
    needed: Collection[Derivation] = EVERY_DERIVATION,
    parts: schemas.RecordParts | None = None,
) -> schemas.IdeaDetail:
    """The idea whole, with `parts` where a batch read already read them beside its other items."""
    return schemas.IdeaDetail(
        **idea_view(session, idea, scores, needed).model_dump(),
        **(parts if parts is not None else record_parts_if(needed, session, idea.number)).model_dump(),
    )
