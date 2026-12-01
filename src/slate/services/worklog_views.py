"""Read worklogs back, with each one's state, stage and tokens derived from the moment of the read.

None is stored. `models.Worklog` decides the state. Its stage is the furthest its links reached, or
`planned` when it wrote a plan document and linked nothing further. Its amounts sum what its
sessions reported inside its spans, and its tokens are the token kinds among them.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Collection
from itertools import chain
from typing import cast

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from slate import models
from slate import schemas
from slate.models.document import PLAN
from slate.models.worklog import STAGE_OF_LINK
from slate.models.worklog import WORKLOG_PLANNED
from slate.models.worklog import WORKLOG_STAGES
from slate.models.worklog import LinkKindName
from slate.models.worklog import WorklogStage
from slate.models.worklog import estimate_column
from slate.schemas.worklog import WorklogState
from slate.services.claim_views import claim_view
from slate.services.cost_amounts import added
from slate.services.cost_amounts import amounts_by_span
from slate.services.cost_amounts import tokens_or_none
from slate.services.document_views import worklog_document_versions
from slate.services.record_summaries import record_summaries
from slate.services.worklog_names import worklog_names
from slate.services.worklogs import open_span

WORKLOG_LOAD_OPTIONS = (
    selectinload(models.Worklog.spans),
    selectinload(models.Worklog.links),
    selectinload(models.Worklog.claim),
)


def worklog_state(worklog: models.Worklog, now: dt.datetime) -> WorklogState:
    if worklog.is_live(now):
        return 'live'
    if worklog.is_expired(now):
        return 'expired'
    return 'ended'


def worklog_stage(worklog: models.Worklog, versions: list[schemas.DocumentVersionRef]) -> WorklogStage:
    stages = [STAGE_OF_LINK[cast(LinkKindName, link.kind)] for link in worklog.links]
    if any(version.kind == PLAN for version in versions):
        stages.append(WORKLOG_PLANNED)
    return max(stages, key=WORKLOG_STAGES.index, default='started')


def worklog_estimate(worklog: models.Worklog) -> schemas.TokenEstimate | None:
    """The tokens by kind the worklog's estimate holds, or None where it estimates no kind."""
    kinds = {kind: getattr(worklog, estimate_column(kind)) for kind in schemas.TokenEstimate.model_fields}
    if all(tokens is None for tokens in kinds.values()):
        return None
    return schemas.TokenEstimate(**kinds)


def worklog_view(
    worklog: models.Worklog,
    record: schemas.RecordSummary,
    span_amounts: dict[int, dict[str, float]],
    versions: list[schemas.DocumentVersionRef],
    now: dt.datetime,
    former_names: list[str],
    waits: list[models.ClaimWait],
    follows: str | None,
) -> schemas.Worklog:
    claim = worklog.claim
    spans = [
        schemas.WorklogSpan(
            session=span.session_id,
            directory=span.directory,
            started_ts=span.started_ts,
            ended_ts=span.held_until(now),
            tokens=tokens_or_none(span_amounts.get(span.id)),
            amounts=span_amounts.get(span.id),
        )
        for span in worklog.spans
    ]
    return schemas.Worklog(
        name=worklog.name,
        former_names=former_names,
        record_number=worklog.record_number,
        sequence=worklog.sequence,
        record=record,
        opened_by=worklog.opened_by,
        step=worklog.step,
        follows=follows,
        estimate=worklog_estimate(worklog),
        started_ts=worklog.started_ts,
        ended_ts=worklog.ended_ts,
        outcome=worklog.outcome,
        ended_by=worklog.ended_by,
        flow_id=worklog.flow_id,
        held_until=worklog.held_until(now),
        state=worklog_state(worklog, now),
        stage=worklog_stage(worklog, versions),
        claim=claim_view(claim, now) if claim is not None else None,
        waits=[schemas.ClaimWait.model_validate(wait) for wait in waits],
        tokens=tokens_or_none(added(span.amounts for span in spans)),
        amounts=added(span.amounts for span in spans),
        spans=spans,
        links=[
            schemas.WorklogLink(
                kind=link.kind, ref=link.ref, repo=link.repo, session=link.session_id, linked_ts=link.linked_ts, linked_by=link.linked_by
            )
            for link in worklog.links
        ],
        document_versions=versions,
    )


def worklog_views(session: Session, worklogs: list[models.Worklog], now: dt.datetime) -> list[schemas.Worklog]:
    summaries = record_summaries(session, [worklog.record_number for worklog in worklogs])
    spans = chain.from_iterable(worklog.spans for worklog in worklogs)
    span_amounts = amounts_by_span(session, (span.id for span in spans))
    ids = [worklog.id for worklog in worklogs]
    versions = worklog_document_versions(session, ids)
    former = former_names(session, ids)
    waits = worklog_waits(session, ids)
    followed = worklog_names(session, (worklog.follows_id for worklog in worklogs))
    return [
        worklog_view(
            worklog,
            summaries[worklog.record_number],
            span_amounts,
            versions.get(worklog.id, []),
            now,
            former.get(worklog.id, []),
            waits.get(worklog.id, []),
            followed.get(worklog.follows_id) if worklog.follows_id is not None else None,
        )
        for worklog in worklogs
    ]


def worklog_waits(session: Session, worklog_ids: Collection[int]) -> dict[int, list[models.ClaimWait]]:
    """Each worklog's waits by its id, oldest first: each wait that began while its claim was on that worklog.

    A wait that names no worklog lists on its claim's current worklog. The release before this column
    writes such waits while it still serves beside the one that reads it.
    """
    if not worklog_ids:
        return {}
    named = models.ClaimWait.worklog_id == models.Worklog.id
    unnamed = and_(models.ClaimWait.worklog_id.is_(None), models.ClaimWait.claim_id == models.Worklog.claim_id)
    rows = session.execute(
        select(models.Worklog.id, models.ClaimWait)
        .join(models.Worklog, or_(named, unnamed))
        .where(models.Worklog.id.in_(list(worklog_ids)))
        .order_by(models.ClaimWait.started_ts, models.ClaimWait.id)
    )
    waits: dict[int, list[models.ClaimWait]] = defaultdict(list)
    for worklog_id, wait in rows:
        waits[worklog_id].append(wait)
    return dict(waits)


def former_names(session: Session, worklog_ids: Collection[int]) -> dict[int, list[str]]:
    """Each name a fold moved the worklog away from, by its id, oldest first."""
    if not worklog_ids:
        return {}
    rows = session.execute(
        select(models.WorklogRedirect.worklog_id, models.WorklogRedirect.name)
        .where(models.WorklogRedirect.worklog_id.in_(list(worklog_ids)))
        .order_by(models.WorklogRedirect.redirected_ts, models.WorklogRedirect.name)
    )
    names: dict[int, list[str]] = defaultdict(list)
    for worklog_id, name in rows:
        names[worklog_id].append(name)
    return dict(names)


def current_worklog(session: Session, session_id: str, now: dt.datetime) -> models.Worklog | None:
    """The live worklog the session is in now, or None when it is in none, or in one whose claim ran out or ended."""
    span = open_span(session, session_id)
    if span is None or not span.worklog.is_live(now):
        return None
    return span.worklog
