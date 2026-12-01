"""When each lane's open work finishes: a Monte Carlo over each lane's weekly closes, run onto the order.

A lane is the work one kind of taker draws from the one order. The `initiative` lane is the active
initiatives, each one slot. The `free` lane is the open issues in no initiative, each root issue one
slot, its children inside its cost.

Throughput counts cost, not items, because slate's items differ in size by orders of magnitude.

- **A week's closes** are the recorded cost of each issue in the lane completed that week, from its
  own worklogs. An initiative's own worklogs, its shape, design, preflight and retro, close in the
  week each ends. Its estimate covers them, so its cost left shrinks as they are spent.
- **A week's arrivals** are the cost of the work new to the lane that week. In the free lane that is
  each root issue filed, whose spend and estimate cover its tree. In the initiative lane it is each
  initiative created, at the cost it closed and its cost left. An issue filed into an
  initiative already in the lane is inside that slot's cost, so it arrives as nothing. A canceled
  root arrives as nothing too.
- **A slot's cost left** is its score's cost, as `services/record_scores.py` derives it, for an
  issue. An initiative's is the larger of its issues' cost left and its estimate left. The score
  prices it by its roots alone, which orders it well but prices it low until its design files its
  issues. One with no estimate draws one at read time, as `services/estimates.py` would write it.

The forecast reads only whole weeks before this one, and only those since the lane first closed
work with a recorded cost. Each run draws one of those weeks at random for each week ahead, and
burns the week's closes less its arrivals off the cost ahead of each slot. That counts every
arrival as landing ahead of every slot, because slate keeps no history of where new work was
placed when it arrived. A slot finishes in the first week whose burn reaches what it and every
slot ahead of it have left. Its p50 and p85 are the weeks by which half and 85 in 100 runs finish
it. Each run's best burn so far rises week by week, so the share of runs finishing a slot by week
`t` is the share whose best burn by `t` reaches it. One pass over the runs then answers every slot.
Where a slot has no cost to price, it and every slot behind it get no date, and those ahead keep
theirs.
"""

from __future__ import annotations

import datetime as dt
import math
import random
import statistics
from bisect import bisect_left
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import Text
from sqlalchemy import any_
from sqlalchemy import bindparam
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.record import Kind
from slate.schemas.forecasts import ForecastGrouping
from slate.schemas.forecasts import Lane
from slate.schemas.forecasts import SlotCostBasis
from slate.schemas.forecasts import Undated
from slate.services.cost_amounts import AMOUNT_SUM
from slate.services.cost_amounts import ITS_AMOUNTS
from slate.services.cost_amounts import weighted_cost
from slate.services.estimates import draft_estimate
from slate.services.estimates import likenesses
from slate.services.estimates import read_history
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import measure_readiness
from slate.services.record_reach import reach_pairs
from slate.services.record_scores import OpenRecord
from slate.services.record_scores import Scores
from slate.services.record_scores import StandIn
from slate.services.record_scores import cost_of
from slate.services.record_scores import estimate_stand_in
from slate.services.record_scores import record_cost
from slate.services.record_scores import score_all

LANES: tuple[Lane, ...] = ('initiative', 'free')
WEEKS_OF_HISTORY = 8
# Under this many whole weeks of closes, a lane's weekly rates say too little to forecast on.
TOO_FEW_WEEKS = 4
RUNS = 1000
HORIZON_WEEKS = 104
# The same draws on every read, so two reads of unchanged records print the same dates.
SEED = 20_000_003
P50 = 0.5
P85 = 0.85


# --- the weeks of history


def week_starts(now: dt.datetime, zone: str, count: int) -> list[dt.datetime]:
    """The Mondays starting the `count` whole weeks before this one in `zone`, oldest first, and this week's Monday last."""
    today = now.astimezone(ZoneInfo(zone)).date()
    monday = today - dt.timedelta(days=today.weekday())
    days = [monday - dt.timedelta(weeks=back) for back in range(count, -1, -1)]
    return [dt.datetime.combine(day, dt.time(), ZoneInfo(zone)) for day in days]


def week_of(moment: dt.datetime, starts: Sequence[dt.datetime]) -> int | None:
    """The index of the whole week holding `moment`, or None outside them. `starts` ends with this week's Monday."""
    index = bisect_right(starts, moment) - 1
    return index if 0 <= index < len(starts) - 1 else None


def own_amounts(session: Session, numbers: Collection[int], kinds: Collection[str]) -> dict[int, dict[str, float]]:
    """Each record's amount of each declared kind in its own worklogs, by its number. One that spent nothing is left out."""
    if not numbers or not kinds:
        return {}
    declared = bindparam('declared_kinds', sorted(kinds), type_=ARRAY(Text))
    rows = session.execute(
        select(models.Worklog.record_number, models.CostAmount.kind, AMOUNT_SUM)
        .join(models.WorklogSpan, models.WorklogSpan.worklog_id == models.Worklog.id)
        .join(models.CostMoment, models.CostMoment.span_id == models.WorklogSpan.id)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(models.Worklog.record_number.in_(list(numbers)), models.CostAmount.kind == any_(declared))
        .group_by(models.Worklog.record_number, models.CostAmount.kind)
    )
    amounts: dict[int, dict[str, float]] = defaultdict(dict)
    for row in rows:
        amounts[row.record_number][row.kind] = float(row.amount)
    return dict(amounts)


@dataclass(frozen=True)
class IssueMoment:
    """An issue filed or closed inside the window, with its lane, the initiative it is in, and whether it heads its tree."""

    number: int
    lane: Lane
    initiative: int | None
    status: str
    created_ts: dt.datetime
    closed_ts: dt.datetime | None
    root: bool


def issues_moving(session: Session, since: dt.datetime) -> list[IssueMoment]:
    """Every issue filed or closed since `since`, outside a someday initiative."""
    rows = session.execute(
        select(
            models.Issue.number,
            models.Issue.status,
            models.Issue.created_ts,
            models.Issue.closed_ts,
            models.Issue.parent_id,
            models.Initiative.number.label('initiative'),
            models.Initiative.status.label('initiative_status'),
        )
        .outerjoin(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
        .where((models.Issue.created_ts >= since) | (models.Issue.closed_ts >= since))
    )
    return [
        IssueMoment(
            row.number,
            'free' if row.initiative is None else 'initiative',
            row.initiative,
            row.status,
            row.created_ts,
            row.closed_ts,
            row.parent_id is None,
        )
        for row in rows
        if row.initiative_status != 'someday'
    ]


@dataclass(frozen=True)
class InitiativeMoment:
    number: int
    status: str
    created_ts: dt.datetime


def initiatives_created(session: Session, since: dt.datetime) -> list[InitiativeMoment]:
    """Every initiative created since `since`, outside someday, each the initiative lane's arrival."""
    rows = session.execute(
        select(models.Initiative.number, models.Initiative.status, models.Initiative.created_ts).where(
            models.Initiative.created_ts >= since, models.Initiative.status != 'someday'
        )
    )
    return [InitiativeMoment(row.number, row.status, row.created_ts) for row in rows]


@dataclass(frozen=True)
class Closing:
    """Work a lane closed: a completed issue at its own cost, or an initiative's own worklog once it ended."""

    lane: Lane
    initiative: int | None
    closed_ts: dt.datetime
    cost: float


def closings(moving: Sequence[IssueMoment], steps: Sequence[Closing], cost: Mapping[int, float]) -> list[Closing]:
    """Every completed issue in the window, then every initiative's own worklog that ended in it."""
    completed = [
        Closing(issue.lane, issue.initiative, issue.closed_ts, cost.get(issue.number, 0.0))
        for issue in moving
        if issue.status == 'completed' and issue.closed_ts is not None
    ]
    return completed + list(steps)


def initiative_steps_ended(session: Session, since: dt.datetime, kinds: Mapping[str, float]) -> list[Closing]:
    """Each worklog on an initiative's own record that ended since `since`, outside someday, at its weighted cost.

    Those are its shape, design, preflight and retro. Its estimate covers them, so the lane closes each one as it closes an issue.
    """
    if not kinds:
        return []
    declared = bindparam('declared_kinds', sorted(kinds), type_=ARRAY(Text))
    rows = session.execute(
        select(models.Worklog.id, models.Worklog.record_number, models.Worklog.ended_ts, models.CostAmount.kind, AMOUNT_SUM)
        .join(models.Initiative, models.Initiative.number == models.Worklog.record_number)
        .join(models.WorklogSpan, models.WorklogSpan.worklog_id == models.Worklog.id)
        .join(models.CostMoment, models.CostMoment.span_id == models.WorklogSpan.id)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(models.Worklog.ended_ts >= since, models.Initiative.status != 'someday', models.CostAmount.kind == any_(declared))
        .group_by(models.Worklog.id, models.Worklog.record_number, models.Worklog.ended_ts, models.CostAmount.kind)
    )
    worklogs: dict[int, tuple[int, dt.datetime, dict[str, float]]] = {}
    for row in rows:
        worklogs.setdefault(row.id, (row.record_number, row.ended_ts, {}))[2][row.kind] = float(row.amount)
    return [Closing('initiative', initiative, ended, weighted_cost(amounts, kinds)) for initiative, ended, amounts in worklogs.values()]


# --- the slots, in the order


@dataclass(frozen=True)
class Slot:
    number: int
    kind: Kind
    title: str
    cost_left: float
    basis: SlotCostBasis
    initiative: int | None
    pursuits: list[int]


def drawn_stand_ins(session: Session, scores: Scores) -> dict[int, StandIn]:
    """An estimate for each active initiative with none of its own, drafted at read time as `write_estimates` would write it.

    An initiative filed before slate estimated has no estimate, and the score's stand-in for it is
    a median of open records, mostly issues. The draft is never added to the session. One with too
    few completed initiatives like it draws none.
    """
    inputs = scores.inputs
    unestimated = [
        number
        for number, record in inputs.records.items()
        if record.kind == Kind.INITIATIVE and estimate_stand_in(inputs.estimates.get(number), inputs.weights) is None
    ]
    if not unestimated:
        return {}
    history = read_history(session, inputs.weights)
    targets = likenesses(session, unestimated)
    drafted = {number: estimate_stand_in(draft_estimate(history, targets[number], first=False), inputs.weights) for number in unestimated}
    return {number: stand_in for number, stand_in in drafted.items() if stand_in is not None}


def initiative_cost_left(scores: Scores, record: OpenRecord, drawn: Mapping[int, StandIn]) -> tuple[float, SlotCostBasis]:
    """The larger of what an initiative's issues have left and what its estimate has left."""
    inputs = scores.inputs
    issues = record_cost(inputs, record)
    stored = estimate_stand_in(inputs.estimates.get(record.number), inputs.weights)
    stand_in = stored or drawn.get(record.number)
    if stand_in is None:
        return issues.amount, issues.basis
    estimated = cost_of(stand_in, inputs.spent.get(record.number, 0.0))
    if inputs.initiative_roots.get(record.number) and issues.amount >= estimated.amount:
        return issues.amount, issues.basis
    if estimated.basis != 'estimate':
        return estimated.amount, estimated.basis
    return estimated.amount, 'initiative_estimate' if stored is not None else 'drawn_initiative_estimate'


def lane_slots(session: Session, scores: Scores, readiness: IssueReadiness, lane: Lane) -> list[Slot]:
    """The lane's slots in the order: each active initiative, or each open root issue in no initiative."""
    records = scores.inputs.records
    pursuits = scores.inputs.pursuits
    if lane == 'initiative':
        numbers = [number for number, record in records.items() if record.kind == Kind.INITIATIVE]
        names = dict(
            session.execute(select(models.Initiative.number, models.Initiative.name).where(models.Initiative.number.in_(numbers))).all()
        )
        drawn = drawn_stand_ins(session, scores)
        slots = []
        for number in sorted(numbers, key=lambda n: readiness.record_sort_key(n, records[n].placed_score)):
            cost, basis = initiative_cost_left(scores, records[number], drawn)
            slots.append(Slot(number, Kind.INITIATIVE, names[number], cost, basis, number, pursuits.get(number, [])))
        return slots
    free = session.execute(
        select(models.Issue.id, models.Issue.number, models.Issue.title, models.Issue.parent_id).where(
            models.Issue.initiative_id.is_(None), models.Issue.status.not_in(CLOSED_ISSUE_STATUSES)
        )
    ).all()
    open_free = {row.id for row in free}
    roots = [row for row in free if row.parent_id not in open_free and row.number in records]
    roots.sort(key=lambda row: readiness.issue_sort_key(row.id, records[row.number].placed_score, row.number))
    slots = []
    for row in roots:
        left = record_cost(scores.inputs, records[row.number])
        slots.append(Slot(row.number, Kind.ISSUE, row.title, left.amount, left.basis, None, pursuits.get(row.number, [])))
    return slots


def expected_total(scores: Scores, number: int) -> float:
    """What an open issue is expected to cost in all: what its work spent, and its cost left. A shelved issue counts its kind's median."""
    inputs = scores.inputs
    record = inputs.records.get(number)
    if record is not None:
        return inputs.spent.get(number, 0.0) + record_cost(inputs, record).amount
    stand_in = inputs.medians.get(Kind.ISSUE) or inputs.median_of_all
    return 0.0 if stand_in is None else stand_in.p50


# --- the Monte Carlo


def best_burns(closes: Sequence[float], arrivals: Sequence[float], runs: int, horizon: int, seed: int) -> list[list[float]]:
    """Each week ahead's best burn so far in every run, sorted highest first, one list per week."""
    draw = random.Random(seed)
    weeks = len(closes)
    nets = [closes[k] - arrivals[k] for k in range(weeks)]
    by_week: list[list[float]] = [[0.0] * runs for _ in range(horizon)]
    for run in range(runs):
        burned = best = 0.0
        for week in range(horizon):
            burned += nets[draw.randrange(weeks)]
            best = max(best, burned)
            by_week[week][run] = best
    for column in by_week:
        column.sort(reverse=True)
    return by_week


def weeks_to_finish(by_week: Sequence[Sequence[float]], cost: float, share: float) -> int | None:
    """The first week ahead by which `share` of the runs burn `cost`, or None inside the horizon."""
    rank = max(math.ceil(share * len(by_week[0])) - 1, 0)
    reached = [column[rank] for column in by_week]
    week = bisect_left(reached, cost)
    return week + 1 if week < len(reached) else None


def compact(amount: float) -> str:
    for size, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if abs(amount) >= size:
            return f'{amount / size:.1f}{suffix}'
    return f'{amount:.0f}'


@dataclass
class LaneFlow:
    weeks: list[schemas.WeekOfFlow]
    weeks_of_closes: int


def root_arrival(scores: Scores, issue: IssueMoment, cost: Mapping[int, float]) -> float:
    """What a root issue filed into the free lane brings: its tree's spend where it completed, that and its cost left where open."""
    if issue.status == 'completed':
        return scores.inputs.spent.get(issue.number, cost.get(issue.number, 0.0))
    if issue.status in CLOSED_ISSUE_STATUSES:
        return 0.0
    return expected_total(scores, issue.number)


def lane_flow(
    lane: Lane,
    moving: Sequence[IssueMoment],
    closed_work: Sequence[Closing],
    created: Sequence[InitiativeMoment],
    starts: Sequence[dt.datetime],
    cost: Mapping[int, float],
    left: Mapping[int, float],
    scores: Scores,
) -> LaneFlow:
    """Each whole week's cost closed in the lane and cost new to it, from the first week it closed any."""
    count = len(starts) - 1
    closed = [0.0] * count
    arrived = [0.0] * count
    done: dict[int, float] = defaultdict(float)
    for work in closed_work:
        if work.lane != lane:
            continue
        if work.initiative is not None:
            done[work.initiative] += work.cost
        if (week := week_of(work.closed_ts, starts)) is not None:
            closed[week] += work.cost
    for issue in moving:
        if issue.lane == lane == 'free' and issue.root and (week := week_of(issue.created_ts, starts)) is not None:
            arrived[week] += root_arrival(scores, issue, cost)
    if lane == 'initiative':
        for initiative in created:
            if (week := week_of(initiative.created_ts, starts)) is not None:
                arrived[week] += done.get(initiative.number, 0.0) + left.get(initiative.number, 0.0)
    first = next((week for week, amount in enumerate(closed) if amount > 0), count)
    weeks = [
        schemas.WeekOfFlow(week_start=start.date(), closed=closed[week], arrived=arrived[week])
        for week, start in enumerate(starts[:-1])
        if week >= first
    ]
    return LaneFlow(weeks, count - first)


def lane_forecast(lane: Lane, flow: LaneFlow, slots: Sequence[Slot], today: dt.date, runs: int, horizon: int) -> schemas.LaneForecast:
    closes = [week.closed for week in flow.weeks]
    arrivals = [week.arrived for week in flow.weeks]
    closed_per_week = statistics.fmean(closes) if closes else None
    arriving_per_week = statistics.fmean(arrivals) if arrivals else None
    lane_undated: Undated | None = None
    note: str | None = None
    if flow.weeks_of_closes < TOO_FEW_WEEKS:
        lane_undated, note = 'too_little_history', f'too little history: {flow.weeks_of_closes} weeks of closes'
    elif closed_per_week is not None and arriving_per_week is not None and arriving_per_week >= closed_per_week:
        lane_undated = 'no_finish'
        note = f'no finish while arrivals outrun closes: {compact(arriving_per_week)} arriving a week, {compact(closed_per_week)} closed'
    by_week = best_burns(closes, arrivals, runs, horizon, SEED) if lane_undated is None and slots else None
    forecasts = []
    ahead = 0.0
    unpriced: int | None = None
    for position, slot in enumerate(slots, start=1):
        if unpriced is None and slot.basis == 'no_estimate':
            unpriced = slot.number
        p50 = p85 = None
        undated: Undated | None = lane_undated
        if by_week is not None and unpriced is not None:
            undated = 'unpriced_ahead'
        elif by_week is not None:
            p50 = weeks_to_finish(by_week, ahead + slot.cost_left, P50)
            p85 = weeks_to_finish(by_week, ahead + slot.cost_left, P85)
            undated = 'beyond_horizon' if p85 is None else None
        forecasts.append(
            schemas.SlotForecast(
                position=position,
                number=slot.number,
                kind='initiative' if slot.kind == Kind.INITIATIVE else 'issue',
                title=slot.title,
                cost_left=slot.cost_left,
                cost_basis=slot.basis,
                cost_ahead=ahead,
                p50_weeks=p50,
                p85_weeks=p85,
                p50_date=None if p50 is None else today + dt.timedelta(weeks=p50),
                p85_date=None if p85 is None else today + dt.timedelta(weeks=p85),
                undated=undated,
                initiative=slot.initiative,
                pursuits=slot.pursuits,
            )
        )
        ahead += slot.cost_left
    if unpriced is not None and note is None:
        note = f'no cost to price #{unpriced}, so it and each slot behind it have no date'
    return schemas.LaneForecast(
        lane=lane,
        weeks_of_closes=flow.weeks_of_closes,
        too_little_history=lane_undated == 'too_little_history',
        closed_per_week=None if flow.weeks_of_closes < TOO_FEW_WEEKS else closed_per_week,
        arriving_per_week=None if flow.weeks_of_closes < TOO_FEW_WEEKS else arriving_per_week,
        no_finish=lane_undated == 'no_finish',
        note=note,
        weeks=flow.weeks,
        slots=forecasts,
    )


# --- grouping the slots


def last_date(slots: Sequence[schemas.SlotForecast], field: str) -> dt.date | None:
    dates = [getattr(slot, field) for slot in slots]
    return None if not dates or any(date is None for date in dates) else max(dates)


def group_undated(held: Sequence[schemas.SlotForecast]) -> Undated | None:
    """Why a group's last date is missing: an undated slot's reason, the horizon only where no other reason holds."""
    reasons = [slot.undated for slot in held if slot.undated is not None]
    return next((reason for reason in reasons if reason != 'beyond_horizon'), reasons[0] if reasons else None)


def days_to_complete(session: Session, initiatives: Collection[int]) -> dict[int, float]:
    """Each completed initiative's days from the earliest worklog that its work reaches to its completion, by its number.

    Only a worklog started by the completion counts. One opened later, such as a retro or a backfill, marks no start.
    """
    if not initiatives:
        return {}
    reach = reach_pairs().subquery('reach')
    rows = session.execute(
        select(reach.c.number, func.min(models.Worklog.started_ts).label('first'), models.Initiative.closed_ts)
        .join(models.Worklog, models.Worklog.record_number == reach.c.reached)
        .join(models.Initiative, models.Initiative.number == reach.c.number)
        .where(
            reach.c.number.in_(list(initiatives)),
            models.Initiative.status == 'completed',
            models.Worklog.started_ts <= models.Initiative.closed_ts,
        )
        .group_by(reach.c.number, models.Initiative.closed_ts)
    )
    return {row.number: (row.closed_ts - row.first).total_seconds() / 86400 for row in rows if row.closed_ts is not None}


def initiative_groups(
    session: Session,
    lanes: Sequence[schemas.LaneForecast],
    closed_work: Sequence[Closing],
    starts: Sequence[dt.datetime],
) -> list[schemas.ForecastGroup]:
    """Each initiative with a slot or closing work in the window, then the slots in no initiative."""
    slots_of: dict[int | None, list[schemas.SlotForecast]] = defaultdict(list)
    for lane in lanes:
        for slot in lane.slots:
            slots_of[slot.initiative].append(slot)
    closed_in: dict[int, list[float]] = defaultdict(lambda: [0.0] * (len(starts) - 1))
    for work in closed_work:
        if work.initiative is not None and (week := week_of(work.closed_ts, starts)) is not None:
            closed_in[work.initiative][week] += work.cost
    numbers = sorted(set(closed_in) | {number for number in slots_of if number is not None})
    initiatives = {
        row.number: row
        for row in session.execute(
            select(models.Initiative.number, models.Initiative.name, models.Initiative.status).where(models.Initiative.number.in_(numbers))
        )
    }
    days = days_to_complete(session, [number for number, row in initiatives.items() if row.status == 'completed'])
    order = sorted(numbers, key=lambda number: (slots_of[number][0].position if slots_of.get(number) else math.inf, number))
    groups = []
    for number in order:
        row = initiatives[number]
        weekly = closed_in.get(number, [0.0] * (len(starts) - 1))
        held = slots_of.get(number, [])
        groups.append(
            schemas.ForecastGroup(
                number=number,
                title=row.name,
                status=row.status,
                slots=[slot.number for slot in held],
                p50_date=last_date(held, 'p50_date'),
                p85_date=last_date(held, 'p85_date'),
                undated=group_undated(held),
                closed_by_week=[schemas.WeekClosed(week_start=start.date(), closed=weekly[week]) for week, start in enumerate(starts[:-1])],
                closed_per_week=statistics.fmean(weekly),
                days_to_complete=days.get(number),
            )
        )
    if slots_of.get(None):
        groups.append(none_group(slots_of[None]))
    return groups


def none_group(held: Sequence[schemas.SlotForecast]) -> schemas.ForecastGroup:
    return schemas.ForecastGroup(
        number=None,
        title=None,
        status=None,
        slots=[slot.number for slot in held],
        p50_date=last_date(held, 'p50_date'),
        p85_date=last_date(held, 'p85_date'),
        undated=group_undated(held),
        closed_by_week=None,
        closed_per_week=None,
        days_to_complete=None,
    )


def pursuit_groups(session: Session, lanes: Sequence[schemas.LaneForecast]) -> list[schemas.ForecastGroup]:
    """Each pursuit some slot reaches, its slots finishing when the last does, then the slots reaching none."""
    slots_of: dict[int | None, list[schemas.SlotForecast]] = defaultdict(list)
    for lane in lanes:
        for slot in lane.slots:
            reached: list[int | None] = list(slot.pursuits) or [None]
            for pursuit in reached:
                slots_of[pursuit].append(slot)
    pursuits = {
        row.number: row
        for row in session.execute(
            select(models.Pursuit.number, models.Pursuit.name, models.Pursuit.status).where(
                models.Pursuit.number.in_([number for number in slots_of if number is not None])
            )
        )
    }
    groups = [
        schemas.ForecastGroup(
            number=number,
            title=pursuits[number].name,
            status=pursuits[number].status,
            slots=[slot.number for slot in held],
            p50_date=last_date(held, 'p50_date'),
            p85_date=last_date(held, 'p85_date'),
            undated=group_undated(held),
            closed_by_week=None,
            closed_per_week=None,
            days_to_complete=None,
        )
        for number, held in sorted(((n, h) for n, h in slots_of.items() if n is not None), key=lambda pair: pair[0])
    ]
    if slots_of.get(None):
        groups.append(none_group(slots_of[None]))
    return groups


# --- the read


def forecast(
    session: Session,
    now: dt.datetime,
    zone: str,
    lanes: Sequence[Lane] = LANES,
    by: ForecastGrouping | None = None,
    weeks_of_history: int = WEEKS_OF_HISTORY,
    runs: int = RUNS,
    horizon: int = HORIZON_WEEKS,
) -> schemas.Forecast:
    """Each lane's finishes, read from the score's held derivation and the order readiness gives."""
    today = now.astimezone(ZoneInfo(zone)).date()
    scores = score_all(session, now, zone)
    readiness = measure_readiness(session, today, now)
    starts = week_starts(now, zone, weeks_of_history)
    moving = issues_moving(session, starts[0])
    kinds = scores.inputs.weights.kinds
    cost = {
        number: weighted_cost(amounts, kinds)
        for number, amounts in own_amounts(session, [issue.number for issue in moving if issue.status == 'completed'], kinds).items()
    }
    initiative_lane = 'initiative' in lanes or by == 'initiative'
    steps = initiative_steps_ended(session, starts[0], kinds) if initiative_lane else []
    closed_work = closings(moving, steps, cost)
    created = initiatives_created(session, starts[0]) if 'initiative' in lanes else []
    slots = {lane: lane_slots(session, scores, readiness, lane) for lane in lanes}
    left = {slot.number: slot.cost_left for slot in slots.get('initiative', [])}
    read = [
        lane_forecast(lane, lane_flow(lane, moving, closed_work, created, starts, cost, left, scores), slots[lane], today, runs, horizon)
        for lane in lanes
    ]
    groups: list[schemas.ForecastGroup] = []
    if by == 'initiative':
        groups = initiative_groups(session, read, closed_work, starts)
    elif by == 'pursuit':
        groups = pursuit_groups(session, read)
    return schemas.Forecast(
        generated_ts=now,
        zone=zone,
        unit=scores.inputs.weights.unit,
        weeks_of_history=weeks_of_history,
        runs=runs,
        horizon_weeks=horizon,
        lanes=read,
        by=by,
        groups=groups,
    )
