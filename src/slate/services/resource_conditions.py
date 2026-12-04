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
from slate.schemas.resource import Condition
from slate.schemas.resource_condition_types import CONDITION_KINDS
from slate.schemas.resource_condition_types import ReadyReason
from slate.schemas.resource_condition_types import StillHoldsReason
from slate.services.claim_views import unended_claim_views
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.record_checks import latest_checks

ConditionStatus = Literal['True', 'False', 'Unknown']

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
    message = ready_message(reason, issue.status, initiative, blocked_by, issue.open_child_count, issue.deferred_until_date, live_holder)
    return ready_condition(reason, message)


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
    if claim is not None and claim.state == 'live' and claim.waiting is not None:
        return Condition(type='NeedsPerson', status='True', reason='ClaimWaitsOnPerson', message=f'waits on {claim.waiting.waiting_on}')
    return Condition(type='NeedsPerson', status='False', reason='NothingAsked')


def record_conditions(
    kind: str, claim: schemas.Claim | None, last_check: schemas.LastCheck | None, ready_of: Condition | None = None
) -> list[Condition]:
    """Each condition type that `CONDITION_KINDS` names for the kind, in the library's order of types.

    A kind that carries `Ready` passes its condition, because only an issue's read measures readiness.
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
            case _:
                raise ValueError(f'the library names the condition type {condition_type}, and slate builds no condition of it')
    return conditions


def issue_conditions(issue: schemas.Issue) -> list[Condition]:
    return record_conditions('issue', issue.claim, issue.last_check, ready(issue))


def initiative_conditions(initiative: schemas.Initiative) -> list[Condition]:
    return record_conditions('initiative', initiative.claim, initiative.last_check)


def idea_conditions(idea: schemas.Idea) -> list[Condition]:
    return record_conditions('idea', idea.claim, None)


def listed_record_conditions(session: Session, rows: Sequence[schemas.RecordListed], zone: str) -> dict[int, list[Condition]]:
    """Each listed record's conditions, read in a few queries for the whole list rather than a read per record.

    A list across kinds carries no claim, check or readiness, so this reads them for every listed
    row. An issue's Ready reads the same readiness that a read of the issue would.
    """
    numbers = [row.number for row in rows]
    today, now = calendar_now(zone)
    claims = unended_claim_views(session, numbers, now)
    checks = latest_checks(session, numbers)
    issue_numbers = [row.number for row in rows if row.kind == 'issue']
    readiness: IssueReadiness | None = measure_readiness(session, today, now) if issue_numbers else None
    issues = {
        row.number: row
        for row in session.execute(
            select(
                models.Issue.id,
                models.Issue.number,
                models.Issue.status,
                models.Issue.deferred_until_date,
                models.Initiative.number.label('initiative_number'),
            )
            .outerjoin(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
            .where(models.Issue.number.in_(issue_numbers))
        ).all()
    }
    conditions: dict[int, list[Condition]] = {}
    for row in rows:
        claim = claims.get(row.number)
        ready_of = None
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
                live_holder,
            )
            ready_of = ready_condition(reason, message)
        conditions[row.number] = record_conditions(row.kind, claim, checks.get(row.number), ready_of)
    return conditions
