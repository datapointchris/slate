"""Where a pursuit's roadmap places each record of its current phase in the queue, ahead of the placed score.

`QueueKey` in `issue_readiness.py` carries three terms from here, after the pin, as Slurm's
multifactor priority weighs fair share ahead of age:

- `off_roadmap` is 0 for an open record in the current phase of an active pursuit's roadmap, the
  lowest phase holding an open record, and 1 for every other. So a later phase, and a someday,
  completed or dropped pursuit's roadmap, keys as off the roadmap.
- `roadmap_focus` is minus the pursuit's focus factor, as `record_scores.py` computes it, so the
  focus shares order two pursuits' current phases. Within one pursuit it ties.
- `roadmap_waiters` is minus the open records of the same roadmap that wait on the record at any
  depth. So the record unblocking the most later work comes first: list scheduling's
  most-successors-first rule.

An issue in an initiative never sits in a roadmap, so it takes its initiative's place.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Mapping
from typing import NamedTuple

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.models.record import Kind
from slate.models.record_lifecycle import ACTIVE
from slate.services.open_records import is_open
from slate.services.record_scores import pursuit_focus_factor
from slate.services.record_scores import pursuit_focus_factors

ON_ROADMAP = 0
OFF_ROADMAP = 1


class RoadmapPlace(NamedTuple):
    off_roadmap: int
    roadmap_focus: float
    roadmap_waiters: int


OFF_THE_ROADMAP = RoadmapPlace(OFF_ROADMAP, 0.0, 0)


class RoadmapEntry(NamedTuple):
    pursuit: int
    phase: int
    is_open: bool


def active_roadmap_entries(session: Session) -> dict[int, RoadmapEntry]:
    """Each record in an active pursuit's roadmap, by number, with its pursuit's number, its phase and whether it is open."""
    record_is_open = or_(
        and_(models.Record.kind == Kind.ISSUE, is_open(Kind.ISSUE)),
        and_(models.Record.kind == Kind.INITIATIVE, is_open(Kind.INITIATIVE)),
        and_(models.Record.kind == Kind.IDEA, models.Idea.number.is_not(None)),
    )
    query = (
        select(models.RecordPursuit.record_number, models.Pursuit.number, models.RecordPursuit.roadmap_phase, record_is_open)
        .join(models.Pursuit, models.Pursuit.id == models.RecordPursuit.pursuit_id)
        .join(models.Record, models.Record.number == models.RecordPursuit.record_number)
        .outerjoin(models.Issue, models.Issue.number == models.RecordPursuit.record_number)
        .outerjoin(models.Initiative, models.Initiative.number == models.RecordPursuit.record_number)
        .outerjoin(models.Idea, models.Idea.number == models.RecordPursuit.record_number)
        .where(models.RecordPursuit.roadmap_phase.is_not(None), models.Pursuit.status == ACTIVE)
    )
    return {
        number: RoadmapEntry(pursuit, phase, bool(open_now))
        for number, pursuit, phase, open_now in session.execute(query)
        if phase is not None
    }


def waiters_in_roadmap(
    entries: Mapping[int, RoadmapEntry], waits: Iterable[tuple[int, int]], initiative_of: Mapping[int, int]
) -> dict[int, set[int]]:
    """Each open roadmap record's open records of the same roadmap waiting on it directly.

    `waits` holds each `(waiter, waited on)` pair of open records. An issue in an initiative reads as
    its initiative, so an initiative waits on whatever one of its issues waits on.
    """

    def member(number: int) -> int | None:
        found = number if number in entries else initiative_of.get(number)
        return found if found is not None and found in entries and entries[found].is_open else None

    waiters: dict[int, set[int]] = defaultdict(set)
    for waiter, waited_on in waits:
        later, earlier = member(waiter), member(waited_on)
        if later is not None and earlier is not None and later != earlier and entries[later].pursuit == entries[earlier].pursuit:
            waiters[earlier].add(later)
    return waiters


def waiting_at_any_depth(number: int, waiters: Mapping[int, set[int]]) -> int:
    """How many records wait on `number`, directly or through another. A loop written around the write check ends."""
    seen: set[int] = set()
    reach = list(waiters.get(number, ()))
    while reach:
        waiter = reach.pop()
        if waiter in seen or waiter == number:
            continue
        seen.add(waiter)
        reach.extend(waiters.get(waiter, ()))
    return len(seen)


def current_phase_places(
    session: Session, now: dt.datetime, zone: str, waits: Iterable[tuple[int, int]], initiative_of: Mapping[int, int]
) -> dict[int, RoadmapPlace]:
    """Each open record in the current phase of an active pursuit's roadmap, by number, with the terms it sorts by.

    Every record this leaves out keys at `OFF_THE_ROADMAP`. The focus factors are read only where a
    current phase holds a record.
    """
    entries = active_roadmap_entries(session)
    current: dict[int, int] = {}
    for entry in entries.values():
        if entry.is_open:
            current[entry.pursuit] = min(entry.phase, current.get(entry.pursuit, entry.phase))
    on_roadmap = [number for number, entry in entries.items() if entry.is_open and entry.phase == current[entry.pursuit]]
    if not on_roadmap:
        return {}
    factors = pursuit_focus_factors(session, now, zone)
    waiters = waiters_in_roadmap(entries, waits, initiative_of)
    return {
        number: RoadmapPlace(ON_ROADMAP, -pursuit_focus_factor(factors, entries[number].pursuit), -waiting_at_any_depth(number, waiters))
        for number in on_roadmap
    }
