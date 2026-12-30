"""The conditions of each resource, derived on every read from what its record's default answer holds.

No condition stores when it last changed. Most of them change with nothing written, as when a
dependency closes or a deferral day arrives, so a stored transition would be wrong at once.
`record_conditions` reads which kinds carry which type from `CONDITION_KINDS`, which is generated
from resource-condition-types-schema.json's `x-kinds`.
"""

import datetime as dt
from collections.abc import Iterable
from collections.abc import Sequence
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.config import get_settings
from slate.models.claim import A_PERSON_ANSWERS
from slate.models.record import Kind
from slate.schemas.resource import Condition
from slate.schemas.resource_condition_types import CONDITION_KINDS
from slate.schemas.resource_condition_types import ReadyReason
from slate.schemas.resource_condition_types import StillHoldsReason
from slate.services.claim_views import unended_claim_views
from slate.services.estimates import estimate_view
from slate.services.estimates import latest_estimates
from slate.services.initiative_waits import waited_on_by_number
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import first_initiative_ready_reason
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.open_records import status_is_open
from slate.services.record_checks import latest_checks

ConditionStatus = Literal['True', 'False', 'Unknown']

# The estimated kind that `FitsOneSession` reads against the size gate.
SIZED_KIND = 'cache_read'

# Each check verdict, `CHECK_VERDICTS` keyed as a check stores it, as the StillHolds reason it names
# and whether the record still holds by it.
STILL_HOLDS: dict[str, tuple[ConditionStatus, StillHoldsReason]] = {
    'holds': ('True', 'Holds'),
    'corrected': ('True', 'Corrected'),
    'done': ('False', 'Done'),
    'gone': ('False', 'Gone'),
    'duplicate': ('False', 'Duplicate'),
    'contradicts': ('False', 'Contradicts'),
    'unclear': ('Unknown', 'Unclear'),
}


def joined(numbers: Iterable[int]) -> str:
    return ', '.join(str(number) for number in numbers)


def ready_message(
    reason: ReadyReason,
    status: str,
    initiative: int | None,
    blocked_by: Sequence[tuple[int, int | None]],
    open_children: int,
    deferred_until: dt.date | None,
    waits_on_event: str | None,
    holder: str | None,
) -> str | None:
    """The reason's detail: what holds the issue back, by number where a record does."""
    match reason:
        case 'Closed':
            return status
        case 'Incoming':
            return 'filed as incoming and not yet accepted'
        case 'InitiativeShelved':
            return f'initiative {initiative} is someday'
        case 'DependencyOpen':
            return f'waits on {joined(number for number, through in blocked_by if through is None)}'
        case 'InitiativeWaits':
            throughs = sorted({through for _, through in blocked_by if through is not None})
            return '; '.join(
                f'initiative {through} waits on {joined(number for number, by in blocked_by if by == through)}' for through in throughs
            )
        case 'ChildrenOpen':
            return f'{open_children} child issue{"s" if open_children != 1 else ""} open'
        case 'Deferred':
            return f'deferred until {deferred_until}'
        case 'WaitsOnEvent':
            return f'waits on {waits_on_event}'
        case 'Claimed':
            return f'held by {holder}' if holder else None
        case 'NothingBlocks':
            return None


def ready_condition(reason: ReadyReason, message: str | None) -> Condition:
    return Condition(type='Ready', status='True' if reason == 'NothingBlocks' else 'False', reason=reason, message=message)


def ready(issue: schemas.Issue) -> Condition:
    reason = issue._ready_reason
    if reason is None:
        raise ValueError(f'issue {issue.number} was read without its readiness, so its Ready condition has no reason')
    live_holder = issue.claim.holder if issue.claim is not None and issue.claim.state == 'live' else None
    blocked_by = [(blocker.number, blocker.through_initiative) for blocker in issue.blocked_by]
    initiative = issue.initiative.number if issue.initiative is not None else None
    message = ready_message(
        reason, issue.status, initiative, blocked_by, issue.open_child_count, issue.deferred_until_date, issue.waits_on_event, live_holder
    )
    return ready_condition(reason, message)


def initiative_ready_message(
    reason: ReadyReason, status: str, depends_on: Sequence[schemas.RecordSummary], holder: str | None
) -> str | None:
    """The reason's detail for an initiative: its status, the open records it waits on by number, or its claim's holder."""
    match reason:
        case 'Closed' | 'InitiativeShelved':
            return status
        case 'DependencyOpen':
            return f'waits on {joined(waited.number for waited in depends_on if status_is_open(Kind(waited.kind), waited.status))}'
        case 'Claimed':
            return f'held by {holder}' if holder else None
        case 'NothingBlocks':
            return None
        case _:
            raise ValueError(f'an initiative carries no Ready reason {reason}, which only an issue derives')


def initiative_ready_of(status: str, claim: schemas.Claim | None, depends_on: Sequence[schemas.RecordSummary]) -> Condition:
    reason = first_initiative_ready_reason(status, claim, depends_on)
    live_holder = claim.holder if claim is not None and claim.state == 'live' else None
    return ready_condition(reason, initiative_ready_message(reason, status, depends_on, live_holder))


def initiative_ready(initiative: schemas.Initiative) -> Condition:
    return initiative_ready_of(initiative.status, initiative.claim, initiative.depends_on)


def held(claim: schemas.Claim | None) -> Condition:
    if claim is not None and claim.state == 'live':
        return Condition(
            type='Held', status='True', reason='LiveClaim', message=f'held by {claim.holder} until {claim.expires_ts:%Y-%m-%dT%H:%MZ}'
        )
    if claim is not None:
        return Condition(
            type='Held', status='False', reason='NoClaim', message=f"{claim.holder}'s claim expired {claim.expires_ts:%Y-%m-%dT%H:%MZ}"
        )
    return Condition(type='Held', status='False', reason='NoClaim')


def still_holds(last_check: schemas.LastCheck | None) -> list[Condition]:
    """The latest check's verdict, or no condition on a record that no check has read."""
    if last_check is None:
        return []
    status, reason = STILL_HOLDS[last_check.verdict]
    message = f'checked {last_check.checked_ts:%Y-%m-%d} by {last_check.checked_by}'
    return [Condition(type='StillHolds', status=status, reason=reason, message=message)]


def needs_person(claim: schemas.Claim | None) -> Condition:
    """True while the live claim waits on a kind that a person answers. A wait on anything else asks nobody, and its message names it."""
    waiting = claim.waiting if claim is not None and claim.state == 'live' else None
    if waiting is not None and A_PERSON_ANSWERS.get(waiting.kind, True):
        return Condition(type='NeedsPerson', status='True', reason='ClaimWaitsOnPerson', message=f'waits on {waiting.waiting_on}')
    if waiting is not None:
        return Condition(
            type='NeedsPerson', status='False', reason='NothingAsked', message=f'waits on {waiting.waiting_on} ({waiting.kind})'
        )
    return Condition(type='NeedsPerson', status='False', reason='NothingAsked')


def mega(tokens: float) -> str:
    return f'{tokens / 1_000_000:.1f}M'


def fits_one_session(estimate: schemas.Estimate | None) -> Condition:
    """Whether the latest estimate's p50 cache read of one session is at or under `SLATE_ISSUE_SIZE_GATE_CACHE_READ`.

    That p50 is of the largest single session on each record like the issue. A whole life sums its
    review rounds and fixes too, so it measures how an issue lands rather than what one session reads.
    """
    gate = get_settings().issue_size_gate.cache_read_tokens
    if estimate is None:
        return Condition(type='FitsOneSession', status='Unknown', reason='NoEstimate')
    sized = next((kind for kind in estimate.kinds if kind.kind == SIZED_KIND), None)
    if sized is None or sized.session_p50 is None:
        if estimate.too_little_history:
            message = f'too little history: {estimate.records_like_it} records like it'
        elif sized is None:
            message = f'the estimate counts no {SIZED_KIND}'
        else:
            message = 'the estimate predates its largest-session percentiles'
        return Condition(type='FitsOneSession', status='Unknown', reason='NoEstimate', message=message)
    p50 = sized.session_p50
    if p50 > gate:
        return Condition(
            type='FitsOneSession',
            status='False',
            reason='EstimateOverGate',
            message=f'largest-session p50 cache read {mega(p50)} over {mega(gate)}',
        )
    return Condition(
        type='FitsOneSession',
        status='True',
        reason='EstimateUnderGate',
        message=f'largest-session p50 cache read {mega(p50)} of {mega(gate)}',
    )


def record_conditions(
    kind: str,
    claim: schemas.Claim | None,
    last_check: schemas.LastCheck | None,
    ready_of: Condition | None = None,
    fits_of: Condition | None = None,
) -> list[Condition]:
    """Each condition type that `CONDITION_KINDS` names for the kind, in the library's order of types.

    A kind that carries `Ready` or `FitsOneSession` passes its condition, because only an issue's
    or an initiative's read measures readiness, and only an issue's reads its latest estimate.
    """
    conditions: list[Condition] = []
    for condition_type, kinds in CONDITION_KINDS.items():
        if kind not in kinds:
            continue
        match condition_type:
            case 'Ready':
                if ready_of is None:
                    raise ValueError(f'the library gives a {kind} a Ready condition, and its read measured no readiness')
                conditions.append(ready_of)
            case 'Held':
                conditions.append(held(claim))
            case 'StillHolds':
                conditions += still_holds(last_check)
            case 'NeedsPerson':
                conditions.append(needs_person(claim))
            case 'FitsOneSession':
                if fits_of is None:
                    raise ValueError(f'the library gives a {kind} a FitsOneSession condition, and its caller passed none')
                conditions.append(fits_of)
            case _:
                raise ValueError(f'the library names the condition type {condition_type}, and slate builds no condition of it')
    return conditions


def issue_conditions(issue: schemas.Issue) -> list[Condition]:
    return record_conditions('issue', issue.claim, issue.last_check, ready(issue), fits_one_session(issue._latest_estimate))


def initiative_conditions(initiative: schemas.Initiative) -> list[Condition]:
    return record_conditions('initiative', initiative.claim, initiative.last_check, initiative_ready(initiative))


def idea_conditions(idea: schemas.Idea) -> list[Condition]:
    return record_conditions('idea', idea.claim, None)


def listed_record_conditions(session: Session, rows: Sequence[schemas.RecordListed], zone: str) -> dict[int, list[Condition]]:
    """Each listed record's conditions, read in a few queries for the whole list rather than a read per record.

    A list across kinds carries no claim, check, readiness or estimate, so this reads them for every
    listed row. An issue's Ready and FitsOneSession, and an initiative's Ready, read what a read of
    the record would.
    """
    numbers = [row.number for row in rows]
    now = calendar_now(zone)[1]
    claims = unended_claim_views(session, numbers, now)
    checks = latest_checks(session, numbers)
    waits = waited_on_by_number(session, [row.number for row in rows if row.kind == 'initiative'])
    issue_numbers = [row.number for row in rows if row.kind == 'issue']
    readiness: IssueReadiness | None = measure_readiness(session, now, zone) if issue_numbers else None
    estimates = latest_estimates(session, issue_numbers) if issue_numbers else {}
    issues = {
        row.number: row
        for row in session.execute(
            select(
                models.Issue.id,
                models.Issue.number,
                models.Issue.status,
                models.Issue.deferred_until_date,
                models.Issue.waits_on_event,
                models.Initiative.number.label('initiative_number'),
            )
            .outerjoin(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
            .where(models.Issue.number.in_(issue_numbers))
        ).all()
    }
    conditions: dict[int, list[Condition]] = {}
    for row in rows:
        claim = claims.get(row.number)
        ready_of = fits_of = None
        if row.kind == 'issue':
            issue = issues[row.number]
            assert readiness is not None
            reason = readiness.ready_reason(issue.id, issue.number, issue.status)
            blocked_by = [(blocking.number, blocking.through_initiative) for blocking in readiness.blocked_by.get(issue.id, ())]
            live_holder = claim.holder if claim is not None and claim.state == 'live' else None
            message = ready_message(
                reason,
                issue.status,
                issue.initiative_number,
                blocked_by,
                readiness.open_child_count.get(issue.id, 0),
                issue.deferred_until_date,
                issue.waits_on_event,
                live_holder,
            )
            ready_of = ready_condition(reason, message)
            fits_of = fits_one_session(estimate_view(estimates[row.number]) if row.number in estimates else None)
        elif row.kind == 'initiative':
            if row.status is None:
                raise ValueError(f'initiative {row.number} listed with no status, so its Ready condition has no reason')
            ready_of = initiative_ready_of(row.status, claim, waits.get(row.number, []))
        conditions[row.number] = record_conditions(row.kind, claim, checks.get(row.number), ready_of, fits_of)
    return conditions
