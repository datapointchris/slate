"""How an issue lands, read from the last `Lands:` line of its description.

Design ends each issue it drafts on that line. Every issue read serves what this reads as
`status.landing`, and the estimates weigh it, so no client parses the line again.
"""

from __future__ import annotations

import re

from slate import schemas

# The line counts only at a line's start, and the last one decides.
LANDS_LINE = re.compile(r'(?m)^Lands:[ \t]*(.*)$')
# The same test in Postgres's regex dialect, so a query loads only the descriptions holding a line.
HAS_LANDS_LINE = '(?n)^Lands:'
PULL_REQUEST = re.compile(r'^(a )?(pull request|pr)\b')
UNKNOWN = 'unknown'


def landing(description: str | None) -> schemas.Landing:
    """The kind that the last `Lands:` line names, and that line's text after `Lands:`."""
    lines = LANDS_LINE.findall(description or '')
    if not lines:
        return schemas.Landing(kind=UNKNOWN, line=None)
    line = lines[-1].strip()
    return schemas.Landing(kind=kind_named(line.lower()), line=line)


def kind_named(said: str) -> str:
    """main, pull-request-with-round, pull-request or no-commit, and unknown for a line naming none."""
    if said.startswith('main'):
        return 'main'
    if PULL_REQUEST.match(said):
        return 'pull-request-with-round' if 'review round' in said and 'no review round' not in said else 'pull-request'
    if said.startswith(('no commit', 'nothing')):
        return 'no-commit'
    return UNKNOWN
