"""Which issues can be taken now, and in what order.

Readiness is derived on every read and never stored, because every input to it
changes elsewhere: a blocker closing, a claim expiring, a deferral day arriving,
a child closing. A stored flag would be wrong the moment any of them moved.

An issue is ready when `first_ready_reason` finds nothing holding it back. That
means all of these hold:

- it is `open`, and no live claim holds it; an expired claim holds nothing
- its deferral day, if any, has arrived in the reader's calendar
- it names no outside event in `waits_on_event`
- every issue it depends on through a `start` edge is closed
- its initiative, while open, waits on no open initiative or issue
- it has no open children, since a parent is finished by its children
- it is not shelved: in a `someday` initiative, which holds ideas not yet
  taken on, with no unclosed issue outside one depending on it at any depth

A `merge` edge leaves the dependent ready and holds only its merge, which
`merge_held_by` lists while the other issue is unclosed. It still raises what
it waits on and unshelves, as a `start` edge does, because the dependent
finishes only once the other issue closes.

An issue is autofixable when none of it, its initiative and its unclosed parent
says `autofix` is false, and the parent is read the same way up the tree. That
is a person's veto on an unattended fix, and says nothing about whether anyone
may take the issue now, which `ready` answers.

The queue is ordered in slots. A slot is an active initiative with the issues
it holds, or a record standing alone: an idea, an initiative with no issues, an
issue outside any active initiative, a pinned issue, or an issue that an upkeep
finish placed above its initiative. Slots sort by pin, then
by `placed_score`, highest first. Every unscored slot sorts after the scored
ones, oldest first. An upkeep finish is the one writer of `placed_score`, so a
slot moves only when an upkeep pass places it again. Inside an initiative its
issues sort by rank. A pinned initiative brings all its issues with it.

An issue something waits on, a dependent or its parent, sorts just ahead of the
earliest of them when that is earlier than its own place, at any depth. That
is priority inheritance from scheduling: without it a blocker placed near the
bottom keeps waiting while the work it gates sits at the top of the queue,
hidden because it is blocked.

`placed_by` names what set each unclosed issue's place, one hop back: the
waiter or parent that raised it, else its initiative's slot, else its own pin,
else its own placed score.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.issue import HOLDS_MERGE
from slate.models.record import Kind
from slate.schemas.queue import PlacedBy
from slate.schemas.resource_condition_types import ReadyReason
from slate.services.claim_views import live_claim_numbers
from slate.services.initiative_waits import HoldingWait
from slate.services.initiative_waits import holding_waits
from slate.services.open_records import is_open

# A slot's own record sorts ahead of whatever the slot holds.
AHEAD_OF_ITS_ISSUES = float('-inf')

# A pinned slot sorts ahead of every unpinned one, whatever its score.
PINNED = 0
UNPINNED = 1

# A scored slot sorts ahead of every unscored one, whatever its score.
SCORED = 0
UNSCORED = 1


def pin_term(pinned_ts: dt.datetime | None) -> int:
    return UNPINNED if pinned_ts is None else PINNED


class QueueKey(NamedTuple):
    """Where a record sorts. The slot comes first, then the place inside it.

    `slot_score` is the slot's placed score negated, so the highest sorts first, and 0 while
    `unscored`. `slot_number` breaks a tie, so an unscored slot sorts oldest first. `ahead` counts
    how many steps before `inner` a waited-on issue sorts, and `tie_rank` and `tie_number` order the
    issues sorting at the same step.
    """

    pin: int
    unscored: int
    slot_score: float
    slot_number: int
    inner_rank: float
    inner_number: int
    ahead: int
    tie_rank: float
    tie_number: int

    @property
    def place_before_ties(self) -> tuple:
        """The key up to the tie, which every issue sorting at one step ahead of a waiter shares."""
        return self[:7]

    @property
    def score(self) -> float | None:
        """The placed score of the key's slot, or None for an unscored slot."""
        return None if self.unscored == UNSCORED else -self.slot_score


def slot_key(placed_score: float | None, number: int, pin: int = UNPINNED) -> QueueKey:
    """The key of a record standing as its own slot: an idea, an initiative, or an issue outside one."""
    unscored, slot_score = (UNSCORED, 0.0) if placed_score is None else (SCORED, -placed_score)
    return QueueKey(pin, unscored, slot_score, number, AHEAD_OF_ITS_ISSUES, 0, 0, 0.0, 0)


def inside_key(slot: QueueKey, rank: float, number: int) -> QueueKey:
    """The key of an issue at `rank` inside the slot `slot` keys."""
    return slot._replace(inner_rank=rank, inner_number=number)


def slot_placed_by(key: QueueKey) -> PlacedBy:
    """What placed a record standing as its own slot at `key`: its own pin, else its own placed score."""
    return 'pin' if key.pin == PINNED else 'own'


def just_ahead_of(waiter: QueueKey, rank: float, number: int) -> QueueKey:
    return waiter._replace(ahead=waiter.ahead - 1, tie_rank=rank, tie_number=number)


class ActiveInitiative(NamedTuple):
    number: int
    key: QueueKey


class Blocking(NamedTuple):
    """An open record holding an unclosed issue back. `through_initiative` is the initiative whose wait holds it, else None."""

    number: int
    through_initiative: int | None


def first_ready_reason(
    issue_id: UUID,
    number: int,
    status: str,
    *,
    shelved: Collection[UUID],
    blocked_by: Mapping[UUID, tuple[Blocking, ...]],
    open_child_count: Mapping[UUID, int],
    deferred: Collection[UUID],
    awaiting_event: Collection[UUID],
    held: Collection[int],
) -> ReadyReason:
    """The first reason, in the order resource-condition-types-schema.json lists them, that holds the issue back.

    `NothingBlocks` is what makes an issue ready, so `measure_readiness` builds `ready` from this.
    A merge edge blocks nothing, so it names no reason.
    """
    if status in CLOSED_ISSUE_STATUSES:
        return 'Closed'
    if status != 'open':
        return 'Incoming'
    if issue_id in shelved:
        return 'InitiativeShelved'
    blocking = blocked_by.get(issue_id, ())
    if any(blocker.through_initiative is None for blocker in blocking):
        return 'DependencyOpen'
    if blocking:
        return 'InitiativeWaits'
    if open_child_count.get(issue_id):
        return 'ChildrenOpen'
    if issue_id in deferred:
        return 'Deferred'
    if issue_id in awaiting_event:
        return 'WaitsOnEvent'
    if number in held:
        return 'Claimed'
    return 'NothingBlocks'


@dataclass(frozen=True)
class IssueReadiness:
    blocked: frozenset[UUID]
    # A record an issue waits on both directly and through its initiative is listed once, as a dependency.
    blocked_by: dict[UUID, tuple[Blocking, ...]]
    # Each unclosed issue's unclosed merge holds by number, which leave it ready and hold its merge.
    merge_held_by: dict[UUID, tuple[int, ...]]
    deferred: frozenset[UUID]
    # Each unclosed issue that names an outside event it waits on.
    awaiting_event: frozenset[UUID]
    shelved: frozenset[UUID]
    # Each record number a live claim holds.
    held: frozenset[int]
    ready: frozenset[UUID]
    autofixable: frozenset[UUID]
    child_count: dict[UUID, int]
    open_child_count: dict[UUID, int]
    # Every unclosed issue's place, the place it would take on its own, the
    # record number of the slot that place is in, and the issue whose wait put
    # it ahead of its own place.
    queue_key: dict[UUID, QueueKey]
    home_key: dict[UUID, QueueKey]
    slot_of: dict[UUID, int]
    raised_by: dict[UUID, int]
    placed_by: dict[UUID, PlacedBy]
    # Each unclosed issue's id by its number, for a read naming an issue only by number, as `raised_by` does.
    unclosed_issue_by_number: dict[int, UUID]
    # Each idea and initiative the queue holds as a slot, by number: an active initiative, with
    # its issues or alone, and an idea nobody has promoted.
    slot_key_by_number: dict[int, QueueKey]

    def ready_reason(self, issue_id: UUID, number: int, status: str) -> ReadyReason:
        """The first reason that holds the issue back, as `first_ready_reason` reads this pass's sets."""
        return first_ready_reason(
            issue_id,
            number,
            status,
            shelved=self.shelved,
            blocked_by=self.blocked_by,
            open_child_count=self.open_child_count,
            deferred=self.deferred,
            awaiting_event=self.awaiting_event,
            held=self.held,
        )

    def sort_key(self, issue: models.Issue) -> QueueKey:
        """A closed issue, or one this pass never read, stands alone at its own placed score."""
        return self.queue_key.get(issue.id) or slot_key(issue.placed_score, issue.number)

    def issue_sort_key(self, issue_id: UUID, placed_score: float | None, number: int) -> QueueKey:
        """A closed issue stands alone at its own placed score, which the queue never reads."""
        return self.queue_key.get(issue_id) or slot_key(placed_score, number)

    def issue_placed_by(self, issue: models.Issue) -> PlacedBy:
        """An issue this pass never read, such as one filed and claimed since, stands alone as `sort_key` places it."""
        return self.placed_by.get(issue.id, 'own')

    def record_sort_key(self, number: int, placed_score: float | None) -> QueueKey:
        """An idea or an initiative the queue holds no slot for, such as a held someday one, stands alone at its own placed score."""
        return self.slot_key_by_number.get(number) or slot_key(placed_score, number)


def issue_waiters(
    parent_of: Mapping[UUID, UUID | None], edges: Iterable[tuple[UUID, UUID]], unclosed: Collection[UUID]
) -> dict[UUID, list[UUID]]:
    """Each unclosed issue's unclosed waiters: each issue that depends on it, then its parent.

    A parent waits on its children, because it is done only once they are. A waiter raises what it
    waits on: `measure_readiness` raises a queue place along these edges, and `record_scores` a score.
    """
    waiters: dict[UUID, list[UUID]] = defaultdict(list)
    for issue_id, depends_on_id in edges:
        if issue_id in unclosed and depends_on_id in unclosed:
            waiters[depends_on_id].append(issue_id)
    for issue_id in unclosed:
        parent_id = parent_of.get(issue_id)
        if parent_id is not None and parent_id in unclosed:
            waiters[issue_id].append(parent_id)
    return dict(waiters)


def holding_slot(number: int, active_initiative: int | None, pinned: bool, own_score: float | None, initiative_score: float | None) -> int:
    """The slot that holds an issue: its active initiative's, else its own.

    A pinned issue takes its own slot. So does one whose own score is higher than the initiative's
    placed score, and any score is higher than an unscored initiative's. `score_all` passes the
    issue's own score now. `measure_readiness` passes its placed score, which an upkeep finish
    writes as that slot's placed score while the initiative holds it. So the queue sorts the issue
    in the slot that the last finish chose, and `record_scores` gives it that slot's score.
    """
    if active_initiative is None or pinned:
        return number
    if own_score is not None and (initiative_score is None or own_score > initiative_score):
        return number
    return active_initiative


def measure_readiness(session: Session, today: dt.date, now: dt.datetime) -> IssueReadiness:
    """Read every issue's light columns once and derive the readiness of all of them.

    One pass over the whole table is cheaper than asking per issue, and the
    inheritance walks the graph anyway, so no subset of rows would be enough.
    """
    columns = (
        models.Issue.id,
        models.Issue.number,
        models.Issue.status,
        models.Issue.initiative_id,
        models.Issue.parent_id,
        models.Issue.deferred_until_date,
        models.Issue.waits_on_event,
        models.Issue.autofix,
        models.Record.rank,
        models.Record.pinned_ts,
        models.Record.placed_score,
    )
    query = select(*columns).join(models.Record, models.Record.number == models.Issue.number)
    rows = {row.id: row for row in session.execute(query).all()}
    active_initiatives = {
        row.id: ActiveInitiative(row.number, slot_key(row.placed_score, row.number, pin_term(row.pinned_ts)))
        for row in session.execute(
            select(
                models.Initiative.id,
                models.Initiative.number,
                models.Record.pinned_ts,
                models.Record.placed_score,
            )
            .join(models.Record, models.Record.number == models.Initiative.number)
            .where(models.Initiative.status == 'active')
        ).all()
    }
    slot_key_by_number = {initiative.number: initiative.key for initiative in active_initiatives.values()}
    for number, pinned_ts, placed_score in session.execute(
        select(models.Idea.number, models.Record.pinned_ts, models.Record.placed_score)
        .join(models.Record, models.Record.number == models.Idea.number)
        .where(is_open(Kind.IDEA))
    ).all():
        slot_key_by_number[number] = slot_key(placed_score, number, pin_term(pinned_ts))
    someday_initiatives = set(session.scalars(select(models.Initiative.id).where(models.Initiative.status == 'someday')).all())
    no_autofix_initiatives = set(session.scalars(select(models.Initiative.id).where(models.Initiative.autofix.is_(False))).all())
    edges = session.execute(
        select(models.IssueDependency.issue_id, models.IssueDependency.depends_on_id, models.IssueDependency.holds)
    ).all()

    unclosed = {issue_id for issue_id, row in rows.items() if row.status not in CLOSED_ISSUE_STATUSES}

    dependents: dict[UUID, list[UUID]] = {}
    open_dependencies: dict[UUID, set[int]] = defaultdict(set)
    open_merge_holds: dict[UUID, set[int]] = defaultdict(set)
    for issue_id, depends_on_id, holds in edges:
        dependents.setdefault(depends_on_id, []).append(issue_id)
        if issue_id in unclosed and depends_on_id in unclosed:
            (open_merge_holds if holds == HOLDS_MERGE else open_dependencies)[issue_id].add(rows[depends_on_id].number)
    merge_held_by = {issue_id: tuple(sorted(numbers)) for issue_id, numbers in open_merge_holds.items()}
    held_waits: dict[UUID, list[HoldingWait]] = defaultdict(list)
    for wait in holding_waits(session):
        held_waits[wait.initiative_id].append(wait)
    blocked_by: dict[UUID, tuple[Blocking, ...]] = {}
    for issue_id in unclosed:
        direct = open_dependencies.get(issue_id, set())
        waits = sorted(held_waits.get(rows[issue_id].initiative_id, []), key=lambda wait: wait.depends_on_number)
        blocking = [Blocking(number, None) for number in sorted(direct)]
        blocking += [Blocking(wait.depends_on_number, wait.initiative_number) for wait in waits if wait.depends_on_number not in direct]
        if blocking:
            blocked_by[issue_id] = tuple(blocking)
    blocked = set(blocked_by)

    child_count: dict[UUID, int] = {}
    open_child_count: dict[UUID, int] = {}
    for issue_id, row in rows.items():
        if row.parent_id is not None:
            child_count[row.parent_id] = child_count.get(row.parent_id, 0) + 1
            if issue_id in unclosed:
                open_child_count[row.parent_id] = open_child_count.get(row.parent_id, 0) + 1

    home_key: dict[UUID, QueueKey] = {}
    slot_of: dict[UUID, int] = {}
    for issue_id in unclosed:
        row = rows[issue_id]
        initiative = active_initiatives.get(row.initiative_id)
        slot_of[issue_id] = (
            holding_slot(row.number, initiative.number, row.pinned_ts is not None, row.placed_score, initiative.key.score)
            if initiative is not None
            else row.number
        )
        if initiative is not None and slot_of[issue_id] == initiative.number:
            home_key[issue_id] = inside_key(initiative.key, row.rank, row.number)
        else:
            home_key[issue_id] = slot_key(row.placed_score, row.number, pin_term(row.pinned_ts))

    queue_key: dict[UUID, QueueKey] = {}
    raised_by: dict[UUID, int] = {}
    raised_as: dict[UUID, PlacedBy] = {}
    walking: set[UUID] = set()
    waiting_on = issue_waiters({issue_id: row.parent_id for issue_id, row in rows.items()}, [edge[:2] for edge in edges], unclosed)

    def place(issue_id: UUID) -> QueueKey | None:
        if issue_id in queue_key:
            return queue_key[issue_id]
        # Every loop through a dependency or a parent edge is refused on write, so
        # re-entering means a row written around that check. Contributing nothing
        # keeps the walk finite.
        if issue_id in walking:
            return None
        walking.add(issue_id)
        row = rows[issue_id]
        best = home_key[issue_id]
        for waiter_id in waiting_on.get(issue_id, []):
            waiter = place(waiter_id)
            if waiter is not None and (ahead := just_ahead_of(waiter, row.rank, row.number)) < best:
                best = ahead
                raised_by[issue_id] = rows[waiter_id].number
                raised_as[issue_id] = 'parent' if waiter_id == row.parent_id else 'waiter'
        walking.discard(issue_id)
        queue_key[issue_id] = best
        return best

    for issue_id in unclosed:
        place(issue_id)

    placed_by = {
        issue_id: raised_as.get(issue_id)
        or ('initiative' if slot_of[issue_id] != rows[issue_id].number else slot_placed_by(home_key[issue_id]))
        for issue_id in unclosed
    }

    deferred = {
        issue_id for issue_id in unclosed if rows[issue_id].deferred_until_date is not None and rows[issue_id].deferred_until_date > today
    }

    awaiting_event = {issue_id for issue_id in unclosed if rows[issue_id].waits_on_event}

    shelved_memo: dict[UUID, bool] = {}

    def is_shelved(issue_id: UUID) -> bool:
        if issue_id in shelved_memo:
            return shelved_memo[issue_id]
        # Seeded before the walk, so a dependency loop written around the write check ends.
        shelved_memo[issue_id] = True
        result = rows[issue_id].initiative_id in someday_initiatives and not any(
            dependent_id in unclosed and not is_shelved(dependent_id) for dependent_id in dependents.get(issue_id, [])
        )
        shelved_memo[issue_id] = result
        return result

    shelved = {issue_id for issue_id in unclosed if is_shelved(issue_id)}

    held = live_claim_numbers(session, now)
    ready = {
        issue_id
        for issue_id in unclosed
        if first_ready_reason(
            issue_id,
            rows[issue_id].number,
            rows[issue_id].status,
            shelved=shelved,
            blocked_by=blocked_by,
            open_child_count=open_child_count,
            deferred=deferred,
            awaiting_event=awaiting_event,
            held=held,
        )
        == 'NothingBlocks'
    }

    withheld_memo: dict[UUID, bool] = {}

    def withheld(issue_id: UUID) -> bool:
        if issue_id in withheld_memo:
            return withheld_memo[issue_id]
        # Seeded before the walk, so a parent loop written around the write check ends.
        withheld_memo[issue_id] = False
        row = rows[issue_id]
        result = not row.autofix or row.initiative_id in no_autofix_initiatives or (row.parent_id in unclosed and withheld(row.parent_id))
        withheld_memo[issue_id] = result
        return result

    autofixable = {issue_id for issue_id in rows if not withheld(issue_id)}

    return IssueReadiness(
        blocked=frozenset(blocked),
        blocked_by=blocked_by,
        merge_held_by=merge_held_by,
        deferred=frozenset(deferred),
        awaiting_event=frozenset(awaiting_event),
        shelved=frozenset(shelved),
        held=frozenset(held),
        ready=frozenset(ready),
        autofixable=frozenset(autofixable),
        child_count=child_count,
        open_child_count=open_child_count,
        queue_key=queue_key,
        home_key=home_key,
        slot_of=slot_of,
        raised_by=raised_by,
        placed_by=placed_by,
        unclosed_issue_by_number={rows[issue_id].number: issue_id for issue_id in unclosed},
        slot_key_by_number=slot_key_by_number,
    )
