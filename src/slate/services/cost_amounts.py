"""Sum what sessions spent by kind.

`cost_moments` holds one row per reported moment, and `cost_amounts` one per moment and kind. A read
scoped to one session narrows the moments by their session and sums each kind over their amounts. A
read over every span sums `span_hour_amounts`, the same amounts already summed by span, UTC hour and
kind, so it never scans every moment. A sum over no reported moment is None, never zero.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence

from sqlalchemy import ARRAY
from sqlalchemy import ColumnElement
from sqlalchemy import DateTime
from sqlalchemy import Integer
from sqlalchemy import Subquery
from sqlalchemy import and_
from sqlalchemy import bindparam
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm import Session

from slate import models

# The kind a session reports once per automatic compaction, which the size gate prices.
COMPACTIONS = 'compactions'
# Each kind a session reports that counts events rather than cost. An estimate draws it beside the
# declared kinds, no weighted cost reads it, and no weights file need declare it.
COUNTED_KINDS: tuple[str, ...] = (COMPACTIONS,)

AMOUNT_SUM = func.sum(models.CostAmount.amount).label('amount')
HOURLY_SUM = func.sum(models.SpanHourAmount.amount).label('amount')
# Joins a query on `cost_moments` to each moment's amounts.
ITS_AMOUNTS = models.CostAmount.key == models.CostMoment.key
ONE_HOUR = dt.timedelta(hours=1)


def hour_of(moment: dt.datetime) -> dt.datetime:
    """The UTC hour that holds `moment`, as `span_hour_amounts` buckets it."""
    return moment.astimezone(dt.UTC).replace(minute=0, second=0, microsecond=0)


def spent_in_stretches(breakpoints: Sequence[dt.datetime]) -> Subquery:
    """What was spent from the first breakpoint up to the last, as `(span_id, stretch, kind, amount)` rows to sum.

    Stretch n runs from `breakpoints[n - 1]` up to `breakpoints[n]`, which must be sorted. Each hour
    that lies inside one stretch comes from `span_hour_amounts`. Each hour that a breakpoint cuts
    comes from its own moments, through the `spent_ts` index, so every sum is exact at its edges.
    """
    first, last = breakpoints[0], breakpoints[-1]
    cut = sorted({hour_of(point) for point in breakpoints if hour_of(point) != point})
    thresholds = bindparam('thresholds', list(breakpoints), type_=ARRAY(DateTime(timezone=True)))

    def stretch_of(column: InstrumentedAttribute[dt.datetime]) -> ColumnElement[int]:
        return literal(1, Integer) if len(breakpoints) == 2 else func.width_bucket(column, thresholds)

    hourly = models.SpanHourAmount
    whole_hours = select(hourly.span_id, stretch_of(hourly.spent_hour).label('stretch'), hourly.kind, hourly.amount).where(
        hourly.spent_hour >= first, hourly.spent_hour < last
    )
    if not cut:
        return whole_hours.subquery('spent')
    cut_hours = (
        select(
            models.CostMoment.span_id,
            stretch_of(models.CostMoment.spent_ts).label('stretch'),
            models.CostAmount.kind,
            models.CostAmount.amount,
        )
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(
            or_(
                *(
                    and_(models.CostMoment.spent_ts >= max(hour, first), models.CostMoment.spent_ts < min(hour + ONE_HOUR, last))
                    for hour in cut
                )
            )
        )
    )
    return union_all(whole_hours.where(hourly.spent_hour.not_in(cut)), cut_hours).subquery('spent')


def added(parts: Iterable[Mapping[str, float] | None]) -> dict[str, float] | None:
    """Each kind summed over the parts that hold amounts, by kind name, or None when none does."""
    counted = [part for part in parts if part is not None]
    if not counted:
        return None
    total: dict[str, float] = defaultdict(float)
    for part in counted:
        for kind, amount in part.items():
            total[kind] += amount
    return dict(sorted(total.items()))


def amounts_of(rows: Iterable) -> dict[str, float]:
    """Each kind's amount over rows carrying `kind` and `amount`, by kind name."""
    return added([{row.kind: row.amount} for row in rows]) or {}


def scaled(amounts: Mapping[str, float], times: float) -> dict[str, float]:
    """Each kind's amount multiplied by `times`, by kind name."""
    return {kind: amount * times for kind, amount in amounts.items()}


def weighted_cost(amounts: Mapping[str, float], weights: Mapping[str, float]) -> float:
    """The amounts weighed into one cost, kind by kind in name order. A kind the weights leave out counts 0, as each counted kind does."""
    return sum(weights.get(kind, 0.0) * amounts[kind] for kind in sorted(amounts))


def amounts_by_span(session: Session, span_ids: Iterable[int]) -> dict[int, dict[str, float]]:
    """Each span's amounts by kind, over the moments placed in it. A span with none is left out."""
    ids = list(span_ids)
    if not ids:
        return {}
    hourly = models.SpanHourAmount
    query = select(hourly.span_id, hourly.kind, HOURLY_SUM).where(hourly.span_id.in_(ids)).group_by(hourly.span_id, hourly.kind)
    by_span: dict[int, list] = defaultdict(list)
    for row in session.execute(query):
        by_span[row.span_id].append(row)
    return {span_id: amounts_of(rows) for span_id, rows in by_span.items()}
