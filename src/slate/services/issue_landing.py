"""How an issue lands, read from the last `Lands:` line of its description.

Design ends each issue it drafts on that line. Every issue read serves what this reads as
`status.landing`, and the estimates weigh it, so no client parses the line again. `LANDING_KINDS`
declares every kind once, the heaviest first, with whether it lands through a review round, so the
estimates merge two landings and a price adds a round from this one table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from slate import schemas


@dataclass(frozen=True)
class LandingKind:
    name: str
    review_round: bool


PULL_REQUEST_WITH_ROUND = LandingKind('pull-request-with-round', review_round=True)
PULL_REQUEST_ALONE = LandingKind('pull-request', review_round=False)
MAIN = LandingKind('main', review_round=False)
NO_COMMIT = LandingKind('no-commit', review_round=False)
UNKNOWN_LANDING = LandingKind('unknown', review_round=False)
# Every kind an issue lands by, the heaviest first, so two issues merged into one land the heavier way.
LANDING_KINDS = (PULL_REQUEST_WITH_ROUND, PULL_REQUEST_ALONE, MAIN, NO_COMMIT, UNKNOWN_LANDING)
LANDING_RANKS = {kind.name: rank for rank, kind in enumerate(LANDING_KINDS)}

# The line counts only at a line's start, and the last one decides.
LANDS_LINE = re.compile(r'(?m)^Lands:[ \t]*(.*)$')
# The same test in Postgres's regex dialect, so a query loads only the descriptions holding a line.
HAS_LANDS_LINE = '(?n)^Lands:'
PULL_REQUEST = re.compile(r'^(a )?(pull request|pr)\b')
UNKNOWN = UNKNOWN_LANDING.name


def landing(description: str | None) -> schemas.Landing:
    """The kind that the last `Lands:` line names, and that line's text after `Lands:`."""
    lines = LANDS_LINE.findall(description or '')
    if not lines:
        return schemas.Landing(kind=UNKNOWN, line=None)
    line = lines[-1].strip()
    return schemas.Landing(kind=kind_named(line.lower()), line=line)


def kind_named(said: str) -> str:
    """The name of the kind in `LANDING_KINDS` that a `Lands:` line's text names, and unknown for a line naming none."""
    if said.startswith('main'):
        return MAIN.name
    if PULL_REQUEST.match(said):
        with_round = 'review round' in said and 'no review round' not in said
        return PULL_REQUEST_WITH_ROUND.name if with_round else PULL_REQUEST_ALONE.name
    if said.startswith(('no commit', 'nothing')):
        return NO_COMMIT.name
    return UNKNOWN


def heavier(first: str, second: str) -> str:
    """The heavier of two landing kinds' names."""
    return min(first, second, key=LANDING_RANKS.__getitem__)


def lands_through_a_review_round(kind: str) -> bool:
    return LANDING_KINDS[LANDING_RANKS[kind]].review_round
