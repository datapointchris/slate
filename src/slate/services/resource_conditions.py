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

from sqlalchemy import case
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.claim import A_PERSON_ANSWERS
from slate.models.record import Kind
from slate.schemas.resource import Condition
from slate.schemas.resource_condition_types import CONDITION_KINDS
from slate.schemas.resource_condition_types import ReadyReason
from slate.schemas.resource_condition_types import StillHoldsReason
from slate.services.claim_views import unended_claim_views
from slate.services.cost_amounts import COMPACTIONS
from slate.services.cost_rates import run_kind_name
from slate.services.estimates import estimate_view
from slate.services.estimates import latest_estimates
from slate.services.initiative_waits import waited_on_by_number
from slate.services.issue_groupings import missing_rates
from slate.services.issue_groupings import price
from slate.services.issue_groupings import pricing_in_force
from slate.services.issue_groupings import run_kind_of
from slate.services.issue_landing import HAS_LANDS_LINE
from slate.services.issue_landing import landing
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import first_initiative_ready_reason
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.open_records import status_is_open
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


def short(cost: float) -> str:
    """A cost to three figures, in millions or thousands where it reaches one."""
    for size, suffix in ((1e9, 'G'), (1e6, 'M'), (1e3, 'k')):
        if abs(cost) >= size:
            return f'{cost / size:.3g}{suffix}'
    return f'{cost:.3g}'


def fits_one_session(estimate: schemas.Estimate | None, pricing: schemas.Pricing, lands: str, in_initiative: bool) -> Condition:
    """Whether the issue whole prices at or below its two halves, from its latest estimate and the cost rates in force.

    Each price is the start, compactions and round of one session, as `services/issue_groupings.py`
    prices it. The whole reads the estimate's largest-session p50 compactions, and each half the p50
    that the estimate stored for it. So the condition reads stored numbers, never the history.
    """
    if not pricing.rates:
        return Condition(
            type='FitsOneSession', status='Unknown', reason='NoCostRates', message='no cost rates pushed; slate cost-rates set pushes them'
        )
    if estimate is None:
        return Condition(type='FitsOneSession', status='Unknown', reason='NoEstimate')
    counted = next((kind for kind in estimate.kinds if kind.kind == COMPACTIONS), None)
    halves = estimate.compactions_session_p50_of_halves
    if counted is None or counted.session_p50 is None or halves is None:
        if estimate.too_little_history:
            message = f'too little history: {estimate.records_like_it} records like it'
        elif not estimate.history_records_with_compactions:
            message = f'no record its estimate drew on had reported {COMPACTIONS}'
        elif counted is None:
            message = f'too few records like it were measured for {COMPACTIONS}'
        else:
            message = f'too few records like its halves were measured for {COMPACTIONS}'
        return Condition(type='FitsOneSession', status='Unknown', reason='NoEstimate', message=message)
    run_kind = run_kind_of(in_initiative)
    if missing := missing_rates(pricing, lands, run_kind):
        message = f'no {", ".join(missing)} rate prices {run_kind_name(run_kind)}'
        return Condition(type='FitsOneSession', status='Unknown', reason='NoCostRates', message=message)
    whole = price(counted.session_p50, lands, run_kind, pricing).cost
    split = sum(price(half, lands, run_kind, pricing).cost for half in halves)
    if split < whole:
        message = f'two halves price {short(split)}, below the whole at {short(whole)} {pricing.unit}'
        return Condition(type='FitsOneSession', status='False', reason='SplitPricesBelowWhole', message=message)
    message = f'the whole prices {short(whole)}, at or below its two halves at {short(split)} {pricing.unit}'
    return Condition(type='FitsOneSession', status='True', reason='WholePricesBelowSplit', message=message)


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


def issue_fits_one_session(issue: schemas.Issue) -> Condition:
    if issue._pricing is None:
        raise ValueError(f'issue {issue.number} was read without the pricing in force, so its FitsOneSession condition has no price')
    return fits_one_session(issue._latest_estimate, issue._pricing, issue.landing.kind, issue.initiative is not None)


def issue_conditions(issue: schemas.Issue) -> list[Condition]:
    return record_conditions('issue', issue.claim, issue.last_check, ready(issue), issue_fits_one_session(issue))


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
    pricing = pricing_in_force(session) if issue_numbers else None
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
                case((models.Issue.description.regexp_match(HAS_LANDS_LINE), models.Issue.description)).label('with_lands_line'),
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
            assert pricing is not None
            estimated = estimate_view(estimates[row.number]) if row.number in estimates else None
            fits_of = fits_one_session(estimated, pricing, landing(issue.with_lands_line).kind, issue.initiative_number is not None)
        elif row.kind == 'initiative':
            if row.status is None:
                raise ValueError(f'initiative {row.number} listed with no status, so its Ready condition has no reason')
            ready_of = initiative_ready_of(row.status, claim, waits.get(row.number, []))
        conditions[row.number] = record_conditions(row.kind, claim, checks.get(row.number), ready_of, fits_of)
    return conditions
