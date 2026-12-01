"""Total the work over a record, a worklog, a repo and a window: its worklogs, sessions, links, moments and amounts by kind.

Every figure is derived on read and none is stored. A scope narrows which worklogs a total reaches:

- A record reaches its own worklogs and those of every record its work reaches through to, which
  `services/record_reach.py` decides.
- A worklog reaches itself.
- A repo reaches its issues' worklogs.

Named together, they narrow together. Naming none reaches every worklog and every message no
worklog held, so that total counts the time sessions spent outside every worklog.

A window narrows each figure to what happened inside it: an amount by when it was spent, a link by
when it was linked, and a session or worklog by whether its time overlapped the window. Each amount
has one moment, so a window's edge splits a span's amounts exactly. The token kinds among the
amounts also go out as tokens, which `message_count` counts the moments of.

A total naming a record carries the estimate its latest preflight set, which nothing narrows, so a
reader sets the spend beside what the record expected.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import Select
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy import union
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import SQLCoreOperations

from slate import models
from slate import schemas
from slate.models.worklog import PREFLIGHT
from slate.models.worklog import WORKLOG_LINK_KINDS
from slate.models.worklog import WORKLOG_STEPS
from slate.models.worklog import estimate_column
from slate.models.worklog import with_worklog_claim
from slate.services.cost_amounts import AMOUNT_SUM
from slate.services.cost_amounts import ITS_AMOUNTS
from slate.services.cost_amounts import added
from slate.services.cost_amounts import amounts_of
from slate.services.cost_amounts import tokens_in
from slate.services.cost_amounts import tokens_or_none
from slate.services.record_reach import within_reach
from slate.services.record_summaries import record_summaries
from slate.services.time_window import TimeWindow
from slate.services.time_window import apply_time_window
from slate.services.worklog_views import worklog_estimate


def reached_by_repo(repo: str) -> ColumnElement[bool]:
    """Whether a worklog sits on an issue in the repo. An empty name reaches the issues on no repo."""
    on_repo = models.Issue.repo == repo if repo else models.Issue.repo.is_(None)
    return models.Worklog.record_number.in_(select(models.Issue.number).where(on_repo))


def scope_worklog_ids(
    session: Session, record: models.Record | None, worklog: models.Worklog | None, repo: str | None
) -> Sequence[int] | None:
    """The ids of the worklogs the scope reaches, or None when it names nothing and so reaches everything.

    They are read once, because a record's reach walks its issue tree and every figure narrows by it.
    """
    conditions = []
    if record is not None:
        conditions.append(within_reach(record, models.Worklog.record_number))
    if worklog is not None:
        conditions.append(models.Worklog.id == worklog.id)
    if repo is not None:
        conditions.append(reached_by_repo(repo))
    return session.scalars(select(models.Worklog.id).where(*conditions)).all() if conditions else None


def overlapping(
    started: SQLCoreOperations[dt.datetime], held_until: SQLCoreOperations[dt.datetime | None], window: TimeWindow
) -> list[ColumnElement[bool]]:
    """The conditions for a stretch of time from `started` to `held_until`, null while it runs, to overlap the window."""
    conditions = []
    if window.until is not None:
        conditions.append(started < window.until)
    if window.since is not None:
        conditions.append(or_(held_until.is_(None), held_until > window.since))
    return conditions


def in_worklog_spans(query: Select) -> Select:
    """Join a query on `cost_moments` to the worklog span each moment was spent in, leaving out moments no worklog held."""
    return query.join(models.WorklogSpan, models.CostMoment.span_id == models.WorklogSpan.id)


def counted_moments(query: Select, worklog_ids: Sequence[int] | None, window: TimeWindow) -> Select:
    """Narrow a query on `cost_moments` to the moments a total counts: in its worklogs' spans, and spent in its window."""
    if worklog_ids is not None:
        query = in_worklog_spans(query).where(models.WorklogSpan.worklog_id.in_(worklog_ids))
    return apply_time_window(query, models.CostMoment.spent_ts, window, zone=None)


def counted_moments_with_worklog(query: Select, worklog_ids: Sequence[int] | None, window: TimeWindow) -> Select:
    """Narrow a query on `cost_moments` as `counted_moments` does, outer-joined to the worklog that held each moment.

    A moment that no worklog held joins none, so its worklog's step reads null, as a worklog's naming no step does.
    """
    if worklog_ids is None:
        query = query.outerjoin(models.WorklogSpan, models.CostMoment.span_id == models.WorklogSpan.id)
    return counted_moments(query, worklog_ids, window).outerjoin(models.Worklog, models.WorklogSpan.worklog_id == models.Worklog.id)


def session_counts(
    session: Session, worklog_ids: Sequence[int] | None, window: TimeWindow, now: dt.datetime
) -> tuple[int, dict[str | None, int]]:
    """Sessions that were in one of the worklogs during the window, or spent an amount the total counts, and how many did so at each step.

    A session that worked in two steps counts in both, so the steps' counts need not sum to the first.
    Amounts are grouped per session and span before the join, which then reads one row per span.
    """
    in_worklogs = with_worklog_claim(
        select(models.WorklogSpan.session_id, models.Worklog.step, true().label('held')).join(models.WorklogSpan.worklog)
    ).where(*overlapping(models.WorklogSpan.started_ts, models.WorklogSpan.held_until(now), window))
    if worklog_ids is not None:
        in_worklogs = in_worklogs.where(models.WorklogSpan.worklog_id.in_(worklog_ids))
    per_span = apply_time_window(
        select(models.CostMoment.session_id, models.CostMoment.span_id).group_by(models.CostMoment.session_id, models.CostMoment.span_id),
        models.CostMoment.spent_ts,
        window,
        zone=None,
    ).subquery('per_span')
    spent = select(per_span.c.session_id, models.Worklog.step, per_span.c.span_id.is_not(None).label('held')).select_from(per_span)
    if worklog_ids is None:
        spent = spent.outerjoin(models.WorklogSpan, per_span.c.span_id == models.WorklogSpan.id)
    else:
        spent = spent.join(models.WorklogSpan, per_span.c.span_id == models.WorklogSpan.id).where(
            models.WorklogSpan.worklog_id.in_(worklog_ids)
        )
    spent = spent.outerjoin(models.Worklog, models.WorklogSpan.worklog_id == models.Worklog.id)
    reached = union(in_worklogs, spent).subquery()
    total = session.scalar(select(func.count(reached.c.session_id.distinct()))) or 0
    by_step = select(reached.c.step, func.count(reached.c.session_id.distinct())).where(reached.c.held).group_by(reached.c.step)
    return total, dict(session.execute(by_step).all())


def worklog_counts(session: Session, worklog_ids: Sequence[int] | None, window: TimeWindow, now: dt.datetime) -> dict[str | None, int]:
    """How many worklogs at each step were under way during the window, or took a link inside it."""
    under_way = with_worklog_claim(select(models.Worklog.id, models.Worklog.step)).where(
        *overlapping(models.Worklog.started_ts, models.Worklog.held_until(now), window)
    )
    linked = apply_time_window(
        select(models.Worklog.id, models.Worklog.step).join(models.WorklogLink, models.WorklogLink.worklog_id == models.Worklog.id),
        models.WorklogLink.linked_ts,
        window,
        zone=None,
    )
    if worklog_ids is not None:
        under_way = under_way.where(models.Worklog.id.in_(worklog_ids))
        linked = linked.where(models.Worklog.id.in_(worklog_ids))
    reached = union(under_way, linked).subquery()
    return dict(session.execute(select(reached.c.step, func.count()).group_by(reached.c.step)).all())


def link_counts(session: Session, worklog_ids: Sequence[int] | None, window: TimeWindow) -> dict[str, int]:
    """Each link kind's distinct refs linked inside the window, with every kind present and zero where none was.

    A ref linked to two worklogs, such as a pull request two goes at one issue both pushed to, counts once.
    """
    query = select(models.WorklogLink.kind, func.count(models.WorklogLink.ref.distinct()).label('refs')).group_by(models.WorklogLink.kind)
    if worklog_ids is not None:
        query = query.where(models.WorklogLink.worklog_id.in_(worklog_ids))
    query = apply_time_window(query, models.WorklogLink.linked_ts, window, zone=None)
    counts = dict.fromkeys(WORKLOG_LINK_KINDS, 0)
    for kind, refs in session.execute(query):
        counts[kind] = refs
    return counts


@dataclass(frozen=True)
class SpentGroup:
    """The counted moments of one model, held by one step's worklogs or by none, and their amounts by kind."""

    model: str | None
    outside: bool
    step: str | None
    moments: int
    amounts: dict[str, float]


def spent_groups(session: Session, worklog_ids: Sequence[int] | None, window: TimeWindow) -> list[SpentGroup]:
    """The counted moments, and their amounts by kind, grouped by model, by whether no worklog held them, and by the holder's step."""
    outside = models.CostMoment.span_id.is_(None).label('outside')
    grouping = (models.CostMoment.model, outside, models.Worklog.step)
    moments = counted_moments_with_worklog(
        select(*grouping, func.count().label('moments')).select_from(models.CostMoment), worklog_ids, window
    )
    sums = counted_moments_with_worklog(
        select(*grouping, models.CostAmount.kind, AMOUNT_SUM).select_from(models.CostMoment).join(models.CostAmount, ITS_AMOUNTS),
        worklog_ids,
        window,
    )
    by_group: dict[tuple, list[Row]] = defaultdict(list)
    for row in session.execute(sums.group_by(*grouping, models.CostAmount.kind)):
        by_group[(row.model, row.outside, row.step)].append(row)
    return [
        SpentGroup(row.model, row.outside, row.step, row.moments, amounts_of(by_group[(row.model, row.outside, row.step)]))
        for row in session.execute(moments.group_by(*grouping))
    ]


def model_tokens(groups: Sequence[SpentGroup]) -> list[schemas.ModelTokens]:
    """Each model's moments and amounts, by model name, with moments that name none last."""
    by_model: dict[str | None, list[SpentGroup]] = defaultdict(list)
    for group in groups:
        by_model[group.model].append(group)
    rows = []
    for model, parts in sorted(by_model.items(), key=lambda item: (item[0] is None, item[0] or '')):
        amounts = added(part.amounts for part in parts) or {}
        rows.append(
            schemas.ModelTokens(model=model, message_count=sum(part.moments for part in parts), tokens=tokens_in(amounts), amounts=amounts)
        )
    return rows


def step_totals(groups: Sequence[SpentGroup], worklogs: dict[str | None, int], sessions: dict[str | None, int]) -> list[schemas.StepTotals]:
    """Each step's worklogs, sessions, moments and amounts, in the order a record goes through the steps, with worklogs naming none last.

    A row counts only the moments a worklog held, so the rows' amounts and the part outside every
    worklog sum to the total's.
    """
    held: dict[str | None, list[SpentGroup]] = defaultdict(list)
    for group in groups:
        if not group.outside:
            held[group.step].append(group)
    position = {step: index for index, step in enumerate(WORKLOG_STEPS)}
    steps = sorted(
        held.keys() | worklogs.keys() | sessions.keys(),
        key=lambda step: (step is None, position.get(step or '', len(position)), step or ''),
    )
    rows = []
    for step in steps:
        amounts = added(group.amounts for group in held.get(step, []))
        rows.append(
            schemas.StepTotals(
                step=step,
                worklog_count=worklogs.get(step, 0),
                session_count=sessions.get(step, 0),
                message_count=sum(group.moments for group in held.get(step, [])),
                tokens=tokens_or_none(amounts),
                amounts=amounts,
            )
        )
    return rows


def preflight_estimate(session: Session, record: models.Record) -> schemas.PreflightEstimate | None:
    """The estimate of the latest preflight worklog on the record itself that holds one.

    A preflight estimates its own record's work, so a worklog on a record the record reaches, such
    as an issue's preflight inside an initiative, estimates other work and is not read.
    """
    holds_one = or_(*(getattr(models.Worklog, estimate_column(kind)).is_not(None) for kind in schemas.TokenEstimate.model_fields))
    worklog = session.scalars(
        select(models.Worklog)
        .where(models.Worklog.record_number == record.number, models.Worklog.step == PREFLIGHT, holds_one)
        .order_by(models.Worklog.sequence.desc())
        .limit(1)
    ).first()
    estimate = worklog_estimate(worklog) if worklog is not None else None
    if worklog is None or estimate is None:
        return None
    return schemas.PreflightEstimate(worklog=worklog.name, tokens=estimate)


def work_totals(
    session: Session,
    now: dt.datetime,
    window: TimeWindow,
    *,
    record: models.Record | None = None,
    worklog: models.Worklog | None = None,
    repo: str | None = None,
) -> schemas.WorkTotals:
    """The totals of the work the scope reaches inside the window, as of `now`.

    `now` decides where a span or worklog whose claim ran out stopped. Where the scope names no
    record, worklog or repo and its moments were reported, the part outside every worklog is a
    count, zero when none fell there.
    """
    worklog_ids = scope_worklog_ids(session, record, worklog, repo)
    groups = spent_groups(session, worklog_ids, window)
    worklogs = worklog_counts(session, worklog_ids, window, now)
    sessions, sessions_by_step = session_counts(session, worklog_ids, window, now)
    amounts = added(group.amounts for group in groups)
    outside = None
    if worklog_ids is None and amounts is not None:
        outside = added(group.amounts for group in groups if group.outside) or {}
    scope = schemas.TotalsScope(
        record=record_summaries(session, [record.number])[record.number] if record is not None else None,
        worklog=worklog.name if worklog is not None else None,
        repo=repo,
        since=window.since,
        until=window.until,
    )
    return schemas.WorkTotals(
        scope=scope,
        worklog_count=sum(worklogs.values()),
        session_count=sessions,
        link_counts=link_counts(session, worklog_ids, window),
        message_count=sum(group.moments for group in groups),
        tokens=tokens_or_none(amounts),
        tokens_outside_worklogs=tokens_or_none(outside),
        amounts=amounts,
        amounts_outside_worklogs=outside,
        tokens_by_model=model_tokens(groups),
        by_step=step_totals(groups, worklogs, sessions_by_step),
        estimate=preflight_estimate(session, record) if record is not None else None,
    )
