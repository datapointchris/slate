"""Each open record's placed score at the end of each day in a window, replayed from the audit trail.

An upkeep finish writes `placed_score` on `records`, and the row trigger keeps each write with its
old and new value. So a record's score at an instant is the `new` of the last write by then, else
the `old` of the first write after it, else the score it holds now. The read takes every write from
the window's start to now, because a write after the window's end still says what the score was
inside it.
"""

from __future__ import annotations

import datetime as dt
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import Text
from sqlalchemy import cast
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.record import Kind
from slate.services.open_records import is_open

# The most days one read answers, so a window left wide never reads the whole trail.
MOST_DAYS = 92
# A sparkline draws a score's shape, so four places carry everything it shows.
PLACES = 4


@dataclass(frozen=True)
class PlacedScoreWrite:
    at: dt.datetime
    old: float | None
    new: float | None


def window_days(since: dt.datetime, until: dt.datetime, zone: str) -> list[dt.date]:
    """Each calendar day in `zone` that the window from `since` to `until` touches, oldest first."""
    tz = ZoneInfo(zone)
    first, last = since.astimezone(tz).date(), max(since, until - dt.timedelta(microseconds=1)).astimezone(tz).date()
    count = (last - first).days + 1
    if count > MOST_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f'the window touches {count} days and one read answers at most {MOST_DAYS}, so narrow since or until',
        )
    return [first + dt.timedelta(days=offset) for offset in range(count)]


def score_at(writes: list[PlacedScoreWrite], at: dt.datetime, now_held: float | None) -> float | None:
    """The placed score just before `at`, from the writes since the window's start, oldest first."""
    before = bisect_left([write.at for write in writes], at)
    if before > 0:
        return writes[before - 1].new
    return writes[0].old if writes else now_held


def placed_score_days(session: Session, zone: str, since: dt.datetime, until: dt.datetime) -> schemas.PlacedScoreDays:
    days = window_days(since, until, zone)
    tz = ZoneInfo(zone)
    ends = [min(dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tz), until) for day in days]
    open_numbers = union_all(
        select(models.Issue.number).where(is_open(Kind.ISSUE)),
        select(models.Initiative.number).where(is_open(Kind.INITIATIVE)),
        select(models.Idea.number),
    ).subquery()
    held = dict(
        session.execute(
            select(models.Record.number, models.Record.placed_score).where(models.Record.number.in_(select(open_numbers)))
        ).all()
    )
    trail = models.RecordChange
    rows = session.execute(
        select(trail.record_id, trail.changed_ts, trail.changes['placed_score'])
        .where(
            trail.table_name == models.Record.__tablename__,
            trail.changed_ts >= since,
            trail.changes.has_key('placed_score'),
            trail.record_id.in_(select(cast(open_numbers.c[0], Text))),
        )
        .order_by(trail.changed_ts, trail.id)
    ).all()
    writes: dict[int, list[PlacedScoreWrite]] = defaultdict(list)
    for record_id, at, change in rows:
        writes[int(record_id)].append(PlacedScoreWrite(at, number_or_none(change, 'old'), number_or_none(change, 'new')))
    shown = sorted(
        number for number, score in held.items() if score is not None or any(write.at < until for write in writes.get(number, []))
    )
    return schemas.PlacedScoreDays(
        zone=zone,
        days=days,
        records=[
            schemas.RecordPlacedScores(number=number, scores=[rounded(score_at(writes.get(number, []), end, held[number])) for end in ends])
            for number in shown
        ],
    )


def number_or_none(change: dict[str, Any], side: str) -> float | None:
    value = change.get(side)
    return None if value is None else float(value)


def rounded(score: float | None) -> float | None:
    return None if score is None else round(score, PLACES)
