"""The slot that holds each issue, and what waits on each, as the queue's order and the scores both read them.

Both readers walk these, so neither imports the other for them: `issue_readiness` reads the order
from the scores' focus factors, and `record_scores` reads the slots and waiters to score.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from uuid import UUID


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
