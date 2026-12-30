"""Each way an initiative's open issues could be grouped, priced at the cost rates in force.

It is the matrix that `slate initiatives scenarios` prints.

`services/issue_groupings.py` drafts the groupings and prices each one. `docs/weights.md` says what a price adds.
"""

from typing import Literal

from slate.schemas.wire_model import WireModel

ScenarioChange = Literal['as_filed', 'merged', 'split']


class GroupPrice(WireModel):
    """One issue that a grouping would file, priced.

    `label` is its number, two numbers joined by `+` for a merged pair, or a number and `a` or `b`
    for a half. `compactions_p50` is the largest-session p50 compactions of the records nearest it,
    null under too little history or where no session reported compactions. `amounts` and `cost`
    are null where it has no compactions or no rate prices it.
    """

    label: str
    numbers: list[int]
    lands: str
    review_round: bool
    compactions_p50: float | None
    amounts: dict[str, float] | None
    cost: float | None


class Scenario(WireModel):
    """One grouping of every open issue, and its totals.

    `grouping` names the change from the issues as filed: `as filed`, a merged pair as two numbers
    joined by ` + `, or a split as a number with `a` and with `b`. `groups` holds every issue on the
    `as filed` row, and only the merged or split issues on any other. Each total sums every issue
    the grouping files, so rows compare whole. A total is null where any issue in it has none.
    """

    grouping: str
    change: ScenarioChange
    numbers: list[int]
    issues: int
    review_rounds: int
    expected_compactions: float | None
    new_sessions: int
    amounts: dict[str, float] | None
    total: float | None
    groups: list[GroupPrice]


class InitiativeScenarios(WireModel):
    """Each grouping of the initiative's open issues, the cheapest first, priced in the unit of the weights in force.

    `run_kind` is the run whose rates price each issue. `unpriced` says why no grouping prices,
    such as no rate pushed for an event a price needs, and is null where the rates price each one.
    """

    number: int
    title: str
    unit: str
    run_kind: str
    unpriced: str | None
    scenarios: list[Scenario]
