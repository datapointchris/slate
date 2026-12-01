"""Where each pursuit stands against the focus in force: its share, the work it drew, and how far under or over its share that is.

Nothing here is stored. Each read derives every figure from the focus, the pursuits, the worklogs
and their amounts, so a reader takes slate's numbers rather than working them out again.
`services/focus_usage_by_day.py` reads each day of a focus through the same functions.

- **Shares fill to 1.** A share the focus named for an active pursuit is taken as given. The active
  pursuits it left unnamed split the rest of 1 evenly. A named pursuit that is no longer active
  leaves, and its part goes to the unnamed ones.
- **Usage is cost, in the unit the weights in force declare.** `usage_window` opens the window at
  the later of the focus's start and `USAGE_WINDOW` before its end, which is the read here. Each
  worklog's amounts in it are weighed into one cost, which splits evenly across the pursuits its
  record reaches: an idea's or an initiative's own, an issue's initiative's. A pursuit's `usage` is
  its part of the cost every pursuit drew. Its output tokens split the same way beside it.
- **The factor is `2 ** (-usage / share)`.** It reads 0.5 at the share, toward 1 under it and
  toward 0 over it. A share of 0 reads 0, because any work at all is over it.
- **The last touch** is the latest on any initiative in the pursuit, as `last_touched` reads one
  for the live board.
"""

from __future__ import annotations

import datetime as dt
from bisect import bisect_left
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import DateTime
from sqlalchemy import Integer
from sqlalchemy import Row
from sqlalchemy import bindparam
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session
from sqlalchemy.orm import defer
from sqlalchemy.orm import load_only
from sqlalchemy.orm import selectinload

from slate import models
from slate import schemas
from slate.services.cost_amounts import AMOUNT_SUM
from slate.services.cost_amounts import ITS_AMOUNTS
from slate.services.cost_amounts import amounts_of
from slate.services.cost_amounts import weighted_cost
from slate.services.focuses import focus_in_force
from slate.services.focuses import focus_view
from slate.services.initiative_touches import last_touched
from slate.services.record_pursuits import issue_pursuits
from slate.services.record_pursuits import pursuits_of
from slate.services.time_window import TimeWindow
from slate.services.time_window import apply_time_window
from slate.services.weights import WeightsInForce
from slate.services.weights import weights_in_force

USAGE_WINDOW = dt.timedelta(days=30)
# The unit focus usage counts in under slate's defaults, which weigh output alone.
OUTPUT_TOKENS = 'output tokens'
# The token kind whose split each read carries beside the cost.
OUTPUT = 'output'


def usage_window(started: dt.datetime | None, until: dt.datetime) -> schemas.FocusWindow:
    """The window usage is counted over, ending at `until`: from the later of the focus's start and `USAGE_WINDOW` before.

    `started` is None where no focus is read. Both bounds are UTC, so the window holds
    `USAGE_WINDOW` of elapsed time across a change of clocks.
    """
    until = until.astimezone(dt.UTC)
    opens = until - USAGE_WINDOW
    return schemas.FocusWindow(since=opens if started is None else max(started.astimezone(dt.UTC), opens), until=until)


@dataclass
class DrawnCost:
    """The window's cost and output tokens by pursuit number, and what reached none."""

    cost: dict[int, float] = field(default_factory=lambda: defaultdict(float))
    output: dict[int, float] = field(default_factory=lambda: defaultdict(float))
    worklogs: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    unattributed_cost: float = 0.0
    unattributed_output: int = 0
    unattributed_worklogs: int = 0


def pursuits_reached(session: Session, numbers: Collection[int]) -> dict[int, list[int]]:
    """The numbers of the pursuits each record reaches, by its number. A record reaching none is left out."""
    issues = session.scalars(
        select(models.Issue)
        .options(load_only(models.Issue.number, models.Issue.initiative_id))
        .options(selectinload(models.Issue.initiative).load_only(models.Initiative.number))
        .where(models.Issue.number.in_(list(numbers)))
    ).all()
    reached = {number: [pursuit.number for pursuit in held] for number, held in issue_pursuits(session, issues).items() if held}
    issue_numbers = {issue.number for issue in issues}
    others = [number for number in numbers if number not in issue_numbers]
    reached |= {number: [pursuit.number for pursuit in held] for number, held in pursuits_of(session, others).items()}
    return reached


@dataclass(frozen=True)
class WorklogSpend:
    """One worklog's cost and output tokens in a window, and the record it is on."""

    record_number: int
    cost: float
    output: int


def split_spend(spends: Mapping[int, WorklogSpend], reached: Mapping[int, list[int]]) -> DrawnCost:
    """Each worklog's cost and output, by worklog id, split evenly across the pursuits its record reaches.

    The worklogs go in id order, so two reads holding the same worklogs add each pursuit's parts in
    the same order. They agree to the last bit wherever each worklog's cost does.
    """
    drawn = DrawnCost()
    for worklog_id in sorted(spends):
        worklog = spends[worklog_id]
        pursuits = reached.get(worklog.record_number, [])
        if not pursuits:
            drawn.unattributed_cost += worklog.cost
            drawn.unattributed_output += worklog.output
            drawn.unattributed_worklogs += 1
        for number in pursuits:
            drawn.cost[number] += worklog.cost / len(pursuits)
            drawn.output[number] += worklog.output / len(pursuits)
            drawn.worklogs[number] += 1
    return drawn


def amounts_by_stretch(session: Session, breakpoints: Sequence[dt.datetime]) -> Sequence[Row]:
    """Each worklog's amount of each kind between each pair of neighboring breakpoints, which must be sorted.

    A row's `stretch` is `width_bucket`'s number. Stretch n is what was spent from
    `breakpoints[n - 1]` up to `breakpoints[n]`. A worklog with nothing spent in a stretch has no
    row for it. Amounts are summed per span before the join, which then reads one row per span,
    stretch and kind. Two breakpoints make one stretch, so the read skips `width_bucket`, which
    costs more per row than the sum.
    """
    stretch: ColumnElement[int]
    if len(breakpoints) == 2:
        stretch = literal(1, Integer)
    else:
        stretch = func.width_bucket(
            models.CostMoment.spent_ts, bindparam('thresholds', list(breakpoints), type_=ARRAY(DateTime(timezone=True)))
        )
    per_span = apply_time_window(
        select(models.CostMoment.span_id, stretch.label('stretch'), models.CostAmount.kind, AMOUNT_SUM)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(models.CostMoment.span_id.is_not(None))
        .group_by(models.CostMoment.span_id, 'stretch', models.CostAmount.kind),
        models.CostMoment.spent_ts,
        TimeWindow(since=breakpoints[0], until=breakpoints[-1]),
        zone=None,
    ).subquery('per_span')
    grouping = (models.WorklogSpan.worklog_id, models.Worklog.record_number, per_span.c.stretch, per_span.c.kind)
    return session.execute(
        select(*grouping, func.sum(per_span.c.amount).label('amount'))
        .select_from(per_span)
        .join(models.WorklogSpan, models.WorklogSpan.id == per_span.c.span_id)
        .join(models.Worklog, models.Worklog.id == models.WorklogSpan.worklog_id)
        .group_by(*grouping)
        .order_by(models.WorklogSpan.worklog_id, per_span.c.stretch, per_span.c.kind)
    ).all()


class CostByStretch:
    """Amounts by worklog, stretch and kind, read once, then weighed and split over any window between two breakpoints.

    Each worklog keeps its stretches in order and its running amount of each kind across them, so a
    window's amounts are two bisections and a subtraction rather than a pass over every stretch.
    Where every amount is a whole number, each kind's amount in a window is the same number that a
    query over the window alone sums, and so is the cost weighed from them. A fractional kind such as
    hours can differ in the last bits, because the subtraction adds in another order.
    """

    def __init__(self, session: Session, breakpoints: Sequence[dt.datetime], weights: Mapping[str, float]):
        rows = amounts_by_stretch(session, breakpoints) if len(breakpoints) > 1 else []
        self.weights = weights
        self.position = {instant: index for index, instant in enumerate(breakpoints)}
        self.records: dict[int, int] = {}
        self.stretches: dict[int, list[int]] = defaultdict(list)
        self.running: dict[int, list[dict[str, float]]] = defaultdict(lambda: [{}])
        for row in rows:
            self.records[row.worklog_id] = row.record_number
            stretches, running = self.stretches[row.worklog_id], self.running[row.worklog_id]
            if not stretches or stretches[-1] != row.stretch:
                stretches.append(row.stretch)
                running.append(dict(running[-1]))
            running[-1][row.kind] = running[-1].get(row.kind, 0.0) + row.amount
        self.reached = pursuits_reached(session, set(self.records.values()))

    def drawn(self, since: dt.datetime, until: dt.datetime) -> DrawnCost:
        """Each worklog's cost from `since` up to `until`, split across the pursuits its record reaches. Both are breakpoints."""
        first, last = self.position[since] + 1, self.position[until]
        spends = {}
        for worklog_id, stretches in self.stretches.items():
            start, stop = bisect_left(stretches, first), bisect_right(stretches, last)
            if stop > start:
                before, after = self.running[worklog_id][start], self.running[worklog_id][stop]
                amounts = {kind: amount - before.get(kind, 0.0) for kind, amount in after.items()}
                spends[worklog_id] = WorklogSpend(
                    self.records[worklog_id], weighted_cost(amounts, self.weights), round(amounts.get(OUTPUT, 0.0))
                )
        return split_spend(spends, self.reached)


def focus_weights(session: Session) -> WeightsInForce:
    """The weights focus usage counts in: the weights in force, or output alone where no weights file was applied.

    slate's defaults declare `units`, which no reporter sends, so under them every amount weighs 0
    and every pursuit's usage would read 0. Output alone is what focus counted before amounts.
    """
    weights = weights_in_force(session)
    return replace(weights, unit=OUTPUT_TOKENS, kinds={OUTPUT: 1.0}) if weights.row is None else weights


def drawn_cost(session: Session, window: schemas.FocusWindow, weights: WeightsInForce | None = None) -> DrawnCost:
    """Each worklog's cost in the window, in the weights focus counts in, split evenly across the pursuits its record reaches."""
    kinds = (weights or focus_weights(session)).kinds
    return CostByStretch(session, [window.since, window.until], kinds).drawn(window.since, window.until)


def spent_outside_worklogs(session: Session, window: schemas.FocusWindow) -> dict[str, float]:
    """What sessions spent in the window while in no worklog, by kind."""
    query = (
        select(models.CostAmount.kind, AMOUNT_SUM)
        .select_from(models.CostMoment)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(models.CostMoment.span_id.is_(None))
        .group_by(models.CostAmount.kind)
    )
    return amounts_of(
        session.execute(apply_time_window(query, models.CostMoment.spent_ts, TimeWindow(since=window.since, until=window.until), zone=None))
    )


def listed(pursuit: models.Pursuit, drawing: Collection[int]) -> bool:
    """Whether a read lists the pursuit: it is active, or `drawing`, the pursuits that drew cost in the window, holds it."""
    return pursuit.status == 'active' or pursuit.number in drawing


def pursuits_listed(session: Session, drawing: Collection[int]) -> list[models.Pursuit]:
    """Each pursuit that `listed` keeps, in number order."""
    return [pursuit for pursuit in session.scalars(select(models.Pursuit).order_by(models.Pursuit.number)) if listed(pursuit, drawing)]


def filled_shares(focus: models.Focus | None, pursuits: Sequence[models.Pursuit]) -> dict[int, tuple[Decimal, bool]]:
    """Each active pursuit's share by number, and whether the focus named it. Empty where no focus is in force."""
    if focus is None:
        return {}
    named = {share.pursuit.number: share.share for share in focus.shares if share.pursuit.status == 'active'}
    unnamed = [pursuit.number for pursuit in pursuits if pursuit.status == 'active' and pursuit.number not in named]
    rest = max(Decimal(1) - sum(named.values(), Decimal(0)), Decimal(0))
    shares = {number: (share, True) for number, share in named.items()}
    shares |= {number: (rest / len(unnamed), False) for number in unnamed}
    return shares


def factor(usage: float, share: Decimal) -> float:
    return 0.0 if share == 0 else 2 ** (-usage / float(share))


def pursuit_figures(
    drawn: DrawnCost, numbers: Collection[int], shares: Mapping[int, tuple[Decimal, bool]]
) -> dict[int, schemas.PursuitFigures]:
    """Each pursuit's figures over the window `drawn` covers, by its number."""
    attributed = sum(drawn.cost.values())
    figures = {}
    for number in numbers:
        cost = drawn.cost.get(number, 0.0)
        usage = cost / attributed if attributed else 0.0
        share, named = shares.get(number, (None, False))
        figures[number] = schemas.PursuitFigures(
            number=number,
            share=None if share is None else float(share),
            share_named=named,
            split_cost=cost,
            split_output_tokens=drawn.output.get(number, 0.0),
            worklog_count=drawn.worklogs.get(number, 0),
            usage=usage,
            factor=None if share is None else factor(usage, share),
        )
    return figures


def pursuits_touched(session: Session, pursuit_ids: Collection[UUID]) -> dict[UUID, dt.datetime]:
    """The latest touch on any initiative in each pursuit, by the pursuit's id. A pursuit holding none is left out."""
    placed = session.execute(
        select(models.RecordPursuit.pursuit_id, models.Initiative)
        .join(models.Initiative, models.Initiative.number == models.RecordPursuit.record_number)
        .options(defer(models.Initiative.description))
        .where(models.RecordPursuit.pursuit_id.in_(list(pursuit_ids)))
    ).all()
    touched = last_touched(session, list({initiative.id: initiative for _, initiative in placed}.values()))
    latest: dict[UUID, dt.datetime] = {}
    for pursuit_id, initiative in placed:
        moment = touched[initiative.number]
        latest[pursuit_id] = max(latest.get(pursuit_id, moment), moment)
    return latest


def furthest_under_first(row: schemas.PursuitFigures) -> tuple:
    return (row.factor is None, -(row.factor or 0), row.split_cost, row.number)


def focus_standing(session: Session, now: dt.datetime, zone: str) -> schemas.FocusStanding:
    """The focus in force at `now`, and each pursuit's standing against it over the window ending `now`."""
    focus = focus_in_force(session, now, zone)
    weights = focus_weights(session)
    window = usage_window(None if focus is None else focus.started_ts, now)
    drawn = drawn_cost(session, window, weights)
    pursuits = pursuits_listed(session, drawn.cost)
    shares = filled_shares(focus, pursuits)
    touched = pursuits_touched(session, [pursuit.id for pursuit in pursuits])
    figures = pursuit_figures(drawn, [pursuit.number for pursuit in pursuits], shares)
    rows = [
        schemas.PursuitStanding(
            **figures[pursuit.number].model_dump(), name=pursuit.name, status=pursuit.status, touched_ts=touched.get(pursuit.id)
        )
        for pursuit in pursuits
    ]
    outside = spent_outside_worklogs(session, window)
    return schemas.FocusStanding(
        focus=None if focus is None else focus_view(focus, now, zone),
        unit=weights.unit,
        window=window,
        pursuits=sorted(rows, key=furthest_under_first),
        unattributed=schemas.UnattributedUsage(
            cost=drawn.unattributed_cost,
            output_tokens=drawn.unattributed_output,
            worklog_count=drawn.unattributed_worklogs,
            outside_worklogs_cost=weighted_cost(outside, weights.kinds),
            outside_worklogs_output_tokens=round(outside.get(OUTPUT, 0.0)),
        ),
    )
