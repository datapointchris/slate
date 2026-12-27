"""The `Ready` reason of each state an issue or an initiative can be in, in the order the library lists the reasons."""

import datetime as dt
from uuid import uuid4

import pytest

from slate import schemas
from slate.schemas.claim import ClaimState
from slate.schemas.resource_condition_types import ReadyReason
from slate.services.issue_readiness import Blocking
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import first_initiative_ready_reason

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


def claim(state: ClaimState) -> schemas.Claim:
    at = dt.datetime(2026, 12, 27, tzinfo=dt.UTC)
    return schemas.Claim(id=1, record_number=NUMBER, holder='claude-code/s1', started_ts=at, expires_ts=at, state=state)


OPEN_ISSUE = schemas.RecordSummary(number=3, kind='issue', title='t', status='open')
# Each kind closes by its own statuses: an issue canceled, an initiative dropped.
CLOSED_WAITS = [
    schemas.RecordSummary(number=4, kind='issue', title='t', status='canceled'),
    schemas.RecordSummary(number=5, kind='initiative', title='n', status='dropped'),
]

# Each row is an initiative's status, its claim and what it waits on, and the reason that names it.
INITIATIVE_DECISIONS: list[tuple[str, schemas.Claim | None, list[schemas.RecordSummary], ReadyReason]] = [
    ('completed', claim('live'), [OPEN_ISSUE], 'Closed'),
    ('dropped', None, [], 'Closed'),
    ('someday', claim('live'), [OPEN_ISSUE], 'InitiativeShelved'),
    ('active', claim('live'), [OPEN_ISSUE, *CLOSED_WAITS], 'DependencyOpen'),
    ('active', claim('live'), CLOSED_WAITS, 'Claimed'),
    ('active', claim('expired'), CLOSED_WAITS, 'NothingBlocks'),
]


@pytest.mark.parametrize(
    ('status', 'held_by', 'waits_on', 'reason'),
    INITIATIVE_DECISIONS,
    ids=[f'{status}-{reason}' for status, _, _, reason in INITIATIVE_DECISIONS],
)
def test_the_first_reason_that_holds_names_the_initiative(status, held_by, waits_on, reason):
    assert first_initiative_ready_reason(status, held_by, waits_on) == reason
