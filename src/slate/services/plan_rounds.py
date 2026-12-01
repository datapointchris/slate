"""A plan's issues as rounds: each round holds the issues whose open dependencies all sit in earlier rounds.

Round 1 waits on nothing open, so its issues can start together, and each later round can start
once the rounds before it land. This is a topological sort by levels, as a build system schedules
targets whose inputs are built. Every open edge counts, a merge edge included, because a round
lands as a unit.
"""

from __future__ import annotations

from collections.abc import Mapping


def plan_rounds(unblocks: Mapping[int, list[int]]) -> dict[int, int]:
    """Each issue's round, from `RecordWork.unblocks`: each issue with the issues waiting on it directly.

    An issue on a cycle, which slate's edges refuse, gets no round.
    """
    waits_on: dict[int, set[int]] = {number: set() for number in unblocks}
    for number, waiting in unblocks.items():
        for dependent in waiting:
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
