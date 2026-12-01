"""A plan's issues as rounds: each round holds the issues whose open start edges all sit in earlier rounds.

Round 1 waits on nothing open, so its issues can start together, and each later round can start
once the rounds before it land. This is a topological sort by levels, as a build system schedules
targets whose inputs are built. A merge edge leaves its issue free to start, as readiness reads it,
so it never moves an issue to a later round. Each row's `merge_held_by` names it instead.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Mapping


def plan_rounds(unblocks: Mapping[int, list[int]], merge_held_by: Mapping[int, Collection[int]]) -> dict[int, int]:
    """Each issue's round, from `RecordWork.unblocks`, with each edge that holds only a merge left out.

    `merge_held_by` is each issue with the issues that its merge waits on. An issue on a cycle,
    which slate's edges refuse, gets no round.
    """
    waits_on: dict[int, set[int]] = {number: set() for number in unblocks}
    for number, waiting in unblocks.items():
        for dependent in waiting:
            if number not in merge_held_by.get(dependent, ()):
                waits_on.setdefault(dependent, set()).add(number)
    rounds: dict[int, int] = {}
    ready = [number for number, dependencies in waits_on.items() if not dependencies]
    level = 1
    while ready:
        for number in ready:
            rounds[number] = level
        level += 1
        ready = [
            number
            for number, dependencies in waits_on.items()
            if number not in rounds and all(dependency in rounds for dependency in dependencies)
        ]
    return rounds
