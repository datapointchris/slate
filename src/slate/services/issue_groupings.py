"""What an issue costs at the cost rates in force, and what each grouping of an initiative's open issues costs.

A price adds only what a grouping changes. The same work lands however the issues are grouped, and
the largest session's amounts already hold its start and its compactions. So a price is a session's
start, its expected compactions at the compaction rate, and a review round where it lands through a
pull request with one. No estimate holds a draft's lines, so every round prices alike. Each part is
its rate's p50, and the weights in force weigh the parts into one cost.

An issue prices at the rates of the run that builds it: `worker.build` in an initiative, because
dispatch-work builds it, and a person's session elsewhere, because take-issue runs there. Where no
rate names that run kind, the price reads the rate across every run kind.

The size gate reads an issue's stored estimate, so it prices on every read without the history. The
matrix drafts each grouping from the history on demand, for one initiative's read: the issues as
filed, each pair that a dependency joins merged, and each issue split in two.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.cost_rate import COMPACTION
from slate.models.cost_rate import REVIEW_ROUND
from slate.models.cost_rate import SESSION_START
from slate.models.issue import DECISION
from slate.models.record import Kind
from slate.services.cost_amounts import added
from slate.services.cost_amounts import scaled
from slate.services.cost_amounts import weighted_cost
from slate.services.cost_rates import rate_view
from slate.services.cost_rates import rates_in_force
from slate.services.cost_rates import run_kind_name
from slate.services.estimates import History
from slate.services.estimates import Likeness
from slate.services.estimates import compactions_session_p50
from slate.services.estimates import halves
from slate.services.estimates import likenesses
from slate.services.estimates import merged
from slate.services.estimates import read_history
from slate.services.issue_landing import PULL_REQUEST_WITH_ROUND
from slate.services.issue_landing import lands_through_a_review_round
from slate.services.open_records import is_open
from slate.services.weights import weights_in_force

BUILD_RUN_KIND = 'worker.build'
PERSON_RUN_KIND = ''


def run_kind_of(in_initiative: bool) -> str:
    return BUILD_RUN_KIND if in_initiative else PERSON_RUN_KIND


def pricing_in_force(session: Session) -> schemas.Pricing:
    weights = weights_in_force(session)
    return schemas.Pricing(tuple(rate_view(row) for row in rates_in_force(session)), weights.unit, dict(weights.kinds))


def rate(pricing: schemas.Pricing, event: str, run_kind: str) -> schemas.CostRate | None:
    """The event's rate for the run kind, else its rate across every run kind, else None."""
    same = [row for row in pricing.rates if row.event == event and row.run_kind in (run_kind, None)]
    return next((row for row in same if row.run_kind == run_kind), None) or next(iter(same), None)


def events_priced(lands: str) -> tuple[str, ...]:
    return (SESSION_START, COMPACTION, REVIEW_ROUND) if lands_through_a_review_round(lands) else (SESSION_START, COMPACTION)


def missing_rates(pricing: schemas.Pricing, lands: str, run_kind: str) -> list[str]:
    """Each event a price of an issue landing this way needs that no rate prices for the run kind."""
    return [event for event in events_priced(lands) if rate(pricing, event, run_kind) is None]


@dataclass(frozen=True)
class Price:
    amounts: dict[str, float]
    cost: float


def price(compactions_p50: float, lands: str, run_kind: str, pricing: schemas.Pricing) -> Price:
    """A session's start, `compactions_p50` compactions, and a round where the issue lands with one, each at its p50.

    Every rate it reads is in force, as `missing_rates` checks first.
    """
    parts = []
    for event in events_priced(lands):
        found = rate(pricing, event, run_kind)
        if found is None:
            raise ValueError(f'no {event} rate prices {run_kind_name(run_kind)}, which missing_rates names first')
        parts.append(scaled(found.p50, compactions_p50) if event == COMPACTION else found.p50)
    amounts = added(parts) or {}
    return Price(amounts, weighted_cost(amounts, pricing.kinds))


@dataclass(frozen=True)
class Draft:
    """One issue that a grouping would file: its label, the open issues it holds, and what makes it alike."""

    label: str
    numbers: tuple[int, ...]
    like: Likeness


def group_price(history: History, pricing: schemas.Pricing, run_kind: str, draft: Draft) -> schemas.GroupPrice:
    compactions = compactions_session_p50(history, draft.like)
    lands = draft.like.lands
    priced = (
        price(compactions, lands, run_kind, pricing) if compactions is not None and not missing_rates(pricing, lands, run_kind) else None
    )
    return schemas.GroupPrice(
        label=draft.label,
        numbers=list(draft.numbers),
        lands=lands,
        review_round=lands_through_a_review_round(lands),
        compactions_p50=compactions,
        amounts=priced.amounts if priced is not None else None,
        cost=priced.cost if priced is not None else None,
    )


def scenario(
    grouping: str,
    change: schemas.ScenarioChange,
    numbers: Iterable[int],
    files: list[schemas.GroupPrice],
    changed: list[schemas.GroupPrice],
) -> schemas.Scenario:
    """The grouping's totals over every issue it `files`, carrying the `changed` ones alone as its groups."""
    compactions = [group.compactions_p50 for group in files]
    costs = [group.cost for group in files]
    priced = all(cost is not None for cost in costs)
    return schemas.Scenario(
        grouping=grouping,
        change=change,
        numbers=sorted(numbers),
        issues=len(files),
        review_rounds=sum(group.review_round for group in files),
        expected_compactions=sum(count for count in compactions if count is not None) if None not in compactions else None,
        new_sessions=len(files),
        amounts=added(group.amounts for group in files) if priced else None,
        total=sum(cost for cost in costs if cost is not None) if priced else None,
        groups=changed,
    )


def open_drafts(session: Session, initiative: models.Initiative) -> list[int]:
    """The initiative's open issues that a session builds, in rank order. A decision issue spends nothing of its own."""
    return list(
        session.scalars(
            select(models.Issue.number)
            .where(models.Issue.initiative_id == initiative.id, is_open(Kind.ISSUE), models.Issue.type != DECISION)
            .order_by(models.Issue.rank, models.Issue.number)
        )
    )


def edges_between(session: Session, numbers: list[int]) -> list[tuple[int, int]]:
    """Each pair of the issues that a dependency joins, the lower number first, once."""
    waiting, waited = models.Issue.__table__.alias('waiting'), models.Issue.__table__.alias('waited')
    rows = session.execute(
        select(waiting.c.number, waited.c.number)
        .select_from(models.IssueDependency)
        .join(waiting, waiting.c.id == models.IssueDependency.issue_id)
        .join(waited, waited.c.id == models.IssueDependency.depends_on_id)
        .where(waiting.c.number.in_(numbers), waited.c.number.in_(numbers))
    ).all()
    return sorted({(min(first, second), max(first, second)) for first, second in rows})


def initiative_scenarios(session: Session, initiative: models.Initiative) -> schemas.InitiativeScenarios:
    """Each grouping of the initiative's open issues, priced, the cheapest first and each unpriced one last."""
    pricing = pricing_in_force(session)
    run_kind = BUILD_RUN_KIND
    numbers = open_drafts(session, initiative)
    likes = likenesses(session, numbers)
    history = read_history(session)
    as_filed = {number: group_price(history, pricing, run_kind, Draft(str(number), (number,), likes[number])) for number in numbers}
    filed = list(as_filed.values())
    scenarios = [scenario('as filed', 'as_filed', [], filed, filed)]
    for first, second in edges_between(session, numbers):
        pair = group_price(history, pricing, run_kind, Draft(f'{first} + {second}', (first, second), merged(likes[first], likes[second])))
        rest = [group for number, group in as_filed.items() if number not in (first, second)]
        scenarios.append(scenario(pair.label, 'merged', (first, second), [*rest, pair], [pair]))
    for number in numbers:
        split = [
            group_price(history, pricing, run_kind, Draft(f'{number}{part}', (number,), half))
            for part, half in zip('ab', halves(likes[number]), strict=True)
        ]
        rest = [group for other, group in as_filed.items() if other != number]
        scenarios.append(scenario(' + '.join(group.label for group in split), 'split', (number,), [*rest, *split], split))
    unpriced = None
    if not pricing.rates:
        unpriced = 'No cost rates are pushed, so no grouping prices. slate cost-rates set pushes them.'
    elif missing := missing_rates(pricing, PULL_REQUEST_WITH_ROUND.name, run_kind):
        unpriced = f'No {", ".join(missing)} rate prices {run_kind_name(run_kind)}, so a grouping needing one has no total.'
    return schemas.InitiativeScenarios(
        number=initiative.number,
        title=initiative.name,
        unit=pricing.unit,
        run_kind=run_kind,
        unpriced=unpriced,
        scenarios=sorted(scenarios, key=lambda each: (each.total is None, each.total or 0.0)),
    )
