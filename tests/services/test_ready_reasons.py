"""The `Ready` reason of each state an issue can be in, in the order the library lists the reasons."""

from uuid import uuid4

import pytest

from slate.schemas.resource_condition_types import ReadyReason
from slate.services.issue_readiness import Blocking
from slate.services.issue_readiness import IssueReadiness

ISSUE = uuid4()
NUMBER = 7
DIRECT = Blocking(3, None)
THROUGH = Blocking(4, 9)


def readiness(
    shelved: bool = False,
    blocked_by: tuple[Blocking, ...] = (),
    open_children: int = 0,
    deferred: bool = False,
    awaiting_event: bool = False,
    held: bool = False,
) -> IssueReadiness:
    return IssueReadiness(
        blocked=frozenset([ISSUE] if blocked_by else []),
        blocked_by={ISSUE: blocked_by} if blocked_by else {},
        merge_held_by={},
        deferred=frozenset([ISSUE] if deferred else []),
        awaiting_event=frozenset([ISSUE] if awaiting_event else []),
        shelved=frozenset([ISSUE] if shelved else []),
        held=frozenset([NUMBER] if held else []),
        ready=frozenset(),
        autofixable=frozenset(),
        child_count={ISSUE: open_children} if open_children else {},
        open_child_count={ISSUE: open_children} if open_children else {},
        queue_key={},
        home_key={},
        slot_of={},
        raised_by={},
        placed_by={},
        unclosed_issue_by_number={},
        slot_key_by_number={},
    )


EVERYTHING = {'shelved': True, 'blocked_by': (DIRECT, THROUGH), 'open_children': 1, 'deferred': True, 'awaiting_event': True, 'held': True}

# Each row is an issue's status and what holds it, and the reason that names it. A row holding
# several things names the first reason, so each reason is read with everything after it also true.
DECISIONS: list[tuple[str, dict, ReadyReason]] = [
    ('completed', EVERYTHING, 'Closed'),
    ('canceled', {}, 'Closed'),
    ('incoming', EVERYTHING, 'Incoming'),
    ('open', EVERYTHING, 'InitiativeShelved'),
    ('open', {**EVERYTHING, 'shelved': False}, 'DependencyOpen'),
    ('open', {**EVERYTHING, 'shelved': False, 'blocked_by': (THROUGH,)}, 'InitiativeWaits'),
    ('open', {'open_children': 2, 'deferred': True, 'awaiting_event': True, 'held': True}, 'ChildrenOpen'),
    ('open', {'deferred': True, 'awaiting_event': True, 'held': True}, 'Deferred'),
    ('open', {'awaiting_event': True, 'held': True}, 'WaitsOnEvent'),
    ('open', {'held': True}, 'Claimed'),
    ('open', {}, 'NothingBlocks'),
]


@pytest.mark.parametrize(('status', 'holds', 'reason'), DECISIONS, ids=[reason for _, _, reason in DECISIONS])
def test_the_first_reason_that_holds_names_the_issue(status, holds, reason):
    assert readiness(**holds).ready_reason(ISSUE, NUMBER, status) == reason
