"""Records in every state that a resource's conditions read, repeated `scale` times.

Each unit holds every `Ready` reason, a dependency chain, a merge-only edge, a shelved initiative, a
deferral, a live claim, an expired claim, a claim waiting on a person, a check of each verdict, an
estimate whose issue prices below its halves, one whose halves price below it and one that no review round
rate prices, an idea, a pursuit and an ended worklog with a pull
request. Each unit writes 18 issues, so a scale
of 600 writes 10,800.
"""

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from dataclasses import field
from itertools import chain

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.models.footprint_member import declared_members
from slate.models.issue import HOLDS_MERGE
from slate.models.record_check import CHECK_VERDICTS
from slate.schemas.resource_condition_types import ReadyReason

HOLDER = 'synthetic-holder'
CLOSED_AT = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.UTC)
# The largest-session p50 compactions of an issue that prices below its halves, and of one whose halves
# price below it, each beside its halves'. At `SYNTHETIC_RATES` the first whole prices 2 and its halves 3,
# and the second 5 and 4.
FITS_WHOLE = (1.0, [0.5, 0.5])
SPLITS = (4.0, [1.0, 1.0])
# Each event's rate in `units`, which slate's default weights count, and in cache read, which a token weights
# file counts. No review round's, so an issue landing through one reads NoCostRates.
SYNTHETIC_RATES = {'session_start': 1.0, 'compaction': 1.0}


@dataclass
class SyntheticRecords:
    """The numbers the generator wrote, grouped by what each one shows."""

    ready: dict[ReadyReason, list[int]] = field(default_factory=lambda: defaultdict(list))
    merge_held: list[int] = field(default_factory=list)
    chains: list[tuple[int, ...]] = field(default_factory=list)
    shelved_initiatives: list[int] = field(default_factory=list)
    waiting_on_person: list[int] = field(default_factory=list)
    expired_claims: list[int] = field(default_factory=list)
    verdicts: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    initiatives: list[int] = field(default_factory=list)
    ideas: list[int] = field(default_factory=list)
    pursuits: list[int] = field(default_factory=list)
    worklogs: list[tuple[int, int]] = field(default_factory=list)

    @property
    def issues(self) -> list[int]:
        return sorted(chain.from_iterable(self.ready.values()))


@dataclass
class Unit:
    """One unit's rows, kept until the flush numbers them."""

    ready: dict[ReadyReason, list[models.Issue]]
    merge_held: models.Issue
    chain: tuple[models.Issue, ...]
    shelved_initiative: models.Initiative
    waits_on: models.Issue
    waiting_initiative: models.Initiative
    claimed: models.Issue
    waiting_on_person: models.Issue
    expired: models.Issue
    checked: list[models.Issue | models.Initiative]
    initiatives: list[models.Initiative]
    ideas: list[models.Idea]
    claimed_idea: models.Idea
    pursuit: models.Pursuit
    worked: models.Issue


def issue(title: str, status: str = 'open', **columns: object) -> models.Issue:
    return models.Issue(title=title, footprint=declared_members('synthetic'), type='task', status=status, **columns)


def unit_rows(index: int, today: dt.date) -> Unit:
    home = models.Initiative(name=f'Home initiative {index}', summary='Holds the unit.')
    shelved = models.Initiative(name=f'Someday initiative {index}', summary='Shelved.', status='someday')
    waiting = models.Initiative(name=f'Waiting initiative {index}', summary='Waits on an issue.')
    first = issue(f'Chain start {index}', initiative=home)
    second = issue(f'Chain middle {index}')
    third = issue(f'Chain end {index}')
    second.dependencies.append(models.IssueDependency(depends_on=first))
    third.dependencies.append(models.IssueDependency(depends_on=second))
    merges_first = issue(f'Merges first {index}')
    merge_held = issue(f'Merges after {index}')
    merge_held.dependencies.append(models.IssueDependency(depends_on=merges_first, holds=HOLDS_MERGE))
    waits_on = issue(f'Waited on by an initiative {index}')
    parent = issue(f'Parent {index}')
    child = issue(f'Child {index}', parent=parent)
    claimed = issue(f'Claimed {index}')
    waiting_on_person = issue(
        f'Claimed and waiting on a person {index}', description='Pick the schema.\n\nLands: a pull request with one review round'
    )
    expired = issue(f'Deferred under an expired claim {index}', deferred_until_date=today + dt.timedelta(days=30))
    closed = issue(f'Closed {index}', status='completed', closed_ts=CLOSED_AT, closed_by=HOLDER, initiative=home)
    ready: dict[ReadyReason, list[models.Issue]] = {
        'Closed': [
            closed,
            issue(f'Canceled {index}', status='canceled', status_reason='superseded', closed_ts=CLOSED_AT, closed_by=HOLDER),
        ],
        'Incoming': [issue(f'Incoming {index}', status='incoming')],
        'InitiativeShelved': [issue(f'Shelved {index}', initiative=shelved)],
        'DependencyOpen': [second, third],
        'InitiativeWaits': [issue(f'In a waiting initiative {index}', initiative=waiting)],
        'ChildrenOpen': [parent],
        'Deferred': [expired],
        'Claimed': [claimed, waiting_on_person],
        'NothingBlocks': [first, merges_first, merge_held, waits_on, child, issue(f'Ready {index}', initiative=home)],
        # Listed last, out of the library's order, so the unit's other records keep their numbers.
        'WaitsOnEvent': [issue(f'Waits on an outside event {index}', waits_on_event='a vendor ships the fix')],
    }
    ideas = [models.Idea(title=f'Idea {index}'), models.Idea(title=f'Claimed idea {index}')]
    return Unit(
        ready=ready,
        merge_held=merge_held,
        chain=(first, second, third),
        shelved_initiative=shelved,
        waits_on=waits_on,
        waiting_initiative=waiting,
        claimed=claimed,
        waiting_on_person=waiting_on_person,
        expired=expired,
        checked=[first, merges_first, waits_on, child, closed, parent, home],
        initiatives=[home, shelved, waiting],
        ideas=ideas,
        claimed_idea=ideas[1],
        pursuit=models.Pursuit(name=f'Pursuit {index}', summary='Gathers the unit.'),
        worked=first,
    )


def estimate(record_number: int, compactions: tuple[float, list[float]], first: bool = True) -> models.RecordEstimate:
    """An issue's estimate of `compactions`: its p50 over each record's whole life and its largest session alike, and its halves'."""
    p50, halves = compactions
    written = models.RecordEstimate(
        record_number=record_number,
        first=first,
        record_kind='issue',
        unit='units',
        like_numbers=[],
        cost_p10=1.0,
        cost_p50=2.0,
        cost_p90=3.0,
        compactions_session_p50_of_halves=halves,
    )
    written.kinds.append(
        models.RecordEstimateKind(
            kind='compactions',
            p10=p50 / 2,
            p50=p50,
            p90=p50 * 2,
            records_with_it=5,
            session_p10=p50 / 2,
            session_p50=p50,
            session_p90=p50 * 2,
        )
    )
    return written


def cost_rates(now: dt.datetime) -> list[models.CostRate]:
    """Each event's rate across every run kind, as `SYNTHETIC_RATES` holds it."""
    return [
        models.CostRate(
            event=event,
            window_start_ts=now - dt.timedelta(days=30),
            window_end_ts=now,
            count=100,
            p50={'units': rate, 'cache_read': rate * 10},
            p90={'units': rate * 3, 'cache_read': rate * 30},
            pushed_by=HOLDER,
        )
        for event, rate in SYNTHETIC_RATES.items()
    ]


def claim(record_number: int, expires_ts: dt.datetime) -> models.Claim:
    return models.Claim(record_number=record_number, holder=HOLDER, expires_ts=expires_ts)


def unit_links(session: Session, unit: Unit, now: dt.datetime) -> None:
    """The rows that name a record by number, written once the flush has numbered the unit."""
    later = now + dt.timedelta(hours=4)
    session.add(models.InitiativeDependency(initiative_id=unit.waiting_initiative.id, depends_on_number=unit.waits_on.number))
    for holder in (unit.claimed, unit.claimed_idea):
        session.add(claim(holder.number, later))
    waiting = claim(unit.waiting_on_person.number, later)
    waiting.waits.append(models.ClaimWait(waiting_on='a person to pick the schema', kind='person'))
    session.add(waiting)
    session.add(claim(unit.expired.number, now - dt.timedelta(hours=1)))
    for verdict, record in zip(sorted(CHECK_VERDICTS), unit.checked, strict=True):
        session.add(models.RecordCheck(record_number=record.number, checked_by=HOLDER, verdict=verdict, evidence='synthetic'))
    session.add_all(
        [
            estimate(unit.claimed.number, FITS_WHOLE),
            estimate(unit.expired.number, SPLITS),
            estimate(unit.waiting_on_person.number, FITS_WHOLE),
        ]
    )
    for joined in (unit.initiatives[0].number, unit.ideas[0].number):
        session.add(models.RecordPursuit(record_number=joined, pursuit_id=unit.pursuit.id))
    worklog = models.Worklog(
        record_number=unit.worked.number,
        sequence=1,
        opened_by=HOLDER,
        step='build',
        started_ts=now - dt.timedelta(hours=2),
        ended_ts=now - dt.timedelta(hours=1),
        outcome='finished',
        ended_by=HOLDER,
    )
    worklog.links.append(
        models.WorklogLink(kind='pull_request', ref=f'https://github.com/example/synthetic/pull/{unit.worked.number}', linked_by=HOLDER)
    )
    session.add(worklog)


def write_synthetic_records(session: Session, scale: int, now: dt.datetime | None = None) -> SyntheticRecords:
    """Write `scale` units into the session and flush, so a request in the same transaction reads them."""
    now = now or dt.datetime.now(dt.UTC)
    units = [unit_rows(index, now.date()) for index in range(scale)]
    for unit in units:
        session.add_all([*unit.initiatives, *unit.ideas, unit.pursuit, *chain.from_iterable(unit.ready.values())])
    session.flush()
    for unit in units:
        unit_links(session, unit, now)
    if session.scalar(select(func.count()).select_from(models.CostRate)) == 0:
        session.add_all(cost_rates(now))
    session.flush()
    written = SyntheticRecords()
    for unit in units:
        for reason, rows in unit.ready.items():
            written.ready[reason].extend(row.number for row in rows)
        written.merge_held.append(unit.merge_held.number)
        written.chains.append(tuple(row.number for row in unit.chain))
        written.shelved_initiatives.append(unit.shelved_initiative.number)
        written.waiting_on_person.append(unit.waiting_on_person.number)
        written.expired_claims.append(unit.expired.number)
        for verdict, record in zip(sorted(CHECK_VERDICTS), unit.checked, strict=True):
            written.verdicts[verdict].append(record.number)
        written.initiatives.extend(initiative.number for initiative in unit.initiatives)
        written.ideas.extend(idea.number for idea in unit.ideas)
        written.pursuits.append(unit.pursuit.number)
        written.worklogs.append((unit.worked.number, 1))
    return written
