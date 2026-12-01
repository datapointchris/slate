"""When two paths that issues name change the same code.

A path is a file or a directory in the issue's repo, and a directory covers everything under it,
as a git pathspec without wildcards does. Two paths overlap when they are equal or one is a
directory holding the other. Two issues overlap when they are on the same repo and any of their
paths do. An issue naming no path overlaps nothing. `plan_overlaps.py` reads which held work
overlaps.
"""

from __future__ import annotations

from collections.abc import Iterable


def paths_overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def meeting(mine: Iterable[str], theirs: Iterable[str]) -> list[str]:
    """Each of `theirs` that overlaps any of `mine`."""
    mine = list(mine)
    return sorted({path for path in theirs if any(paths_overlap(own, path) for own in mine)})
