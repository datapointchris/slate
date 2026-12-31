"""Each record's cost estimate: p10, p50 and p90 per declared kind, drawn from the completed records nearest it.

A record's recorded cost is the amount of each declared kind spent in its worklogs, and in those of
every record its work reaches, as `services/record_reach.py` reaches them. The amounts are the
rows of `cost_amounts` of that kind. A completed record with no amount in any declared kind has no
recorded cost and stands behind no estimate.

The reference class is the completed records of the same kind. An idea's is drawn by its judged
size: completed free issues for one issue, the completed initiatives nearest in issue count for
more, and the completed records promoted from an idea until it is sized. A judged size writes a
later estimate. Each is scored by how far it sits from the record. Another type, repo,
landing or initiative membership each adds its weight. Description length and paths named each add
their weight times the log2 of their ratio. The `nearest` closest stand behind the estimate. For an
issue, those seven constants are the newest set that `services/estimate_fit.py` fitted, or the
code's constants below where none was fitted. A fit scores only issues, so an initiative or an idea
draws with the code's constants. Each estimate names the set it drew with. Under
`TOO_LITTLE_HISTORY` of them, the estimate keeps their numbers and no percentiles.

A record's first estimate is written as the transaction creating it commits, by a listener, so
every path creating a record writes one. The listener writes it in a savepoint and logs a failure,
so a failed estimate leaves the record without one rather than failing its create. A promotion's
new kind writes a later one beside it. An open record that holds none, because it was created
before the listener or its estimate failed, gains its first at an upkeep pass's finish. The same
finish estimates again each open issue whose latest estimate lacks its session percentiles, or drew
on half as many records holding compactions as the history holds now.

Each kind also keeps the p10, p50 and p90 of each record's largest single worklog span, as
`session_p10`, `session_p50` and `session_p90`. A record's whole life sums its review rounds and
fixes too, so it measures how an issue lands rather than what one session reads. An initiative's
estimate leaves them null.

An estimate draws each declared kind and each counted kind, `COUNTED_KINDS`, that some record's
work reported. A counted kind counts events rather than cost, so no weighted cost reads it. A
session reports it only once its reporter counts it, so a record whose work began before the
first report may have spent it unreported. `Counted` names the records measured since, and only
those stand behind the kind, nearest first. An issue's estimate also keeps the largest-session p50
compactions of each of its two halves, drawn from the measured records nearest each half. A half
keeps the issue's type, repos, landing and membership, with half its description length and half
its paths. `FitsOneSession` prices the issue whole against its halves at the cost rates in force,
as `services/issue_groupings.py` prices them.

When an edit to an open issue changes a column that its likeness reads, the same listener writes a
later estimate. `LIKENESS_COLUMNS` derives those columns from the select that `likenesses` runs. An
edit of its footprint through the issue routes writes one too, as `note_footprint_edit` notes it. A
reopen writes one too, because the issue may have changed while it was closed. A title edit, any
other status change, or a commit linked to the issue's worklog writes none, even where the link
grows the footprint.

Each worklog opened with a step on an initiative writes a later estimate marked with that step, by
the same listener. One that opens the step the latest estimate already carries writes none. From
preflight on, the estimate sums two parts, so it covers what a nearest-neighbor estimate covers.
One part is each root issue's estimate, written again first. The other is the initiative's own
steps, drawn from what the nearest completed initiatives spent in their own worklogs. A step
estimate never draws on the initiative's own issues, so the retro's estimate has not seen the build.
"""

from __future__ import annotations

import datetime as dt
import heapq
import math
import statistics
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
from dataclasses import replace
from typing import Any
from typing import cast

import structlog
from sqlalchemy import Column
from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import ScalarSelect
from sqlalchemy import Subquery
from sqlalchemy import Text
from sqlalchemy import any_
from sqlalchemy import bindparam
from sqlalchemy import case
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy import union_all
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session
from sqlalchemy.orm import UOWTransaction
from sqlalchemy.orm.attributes import get_history
from sqlalchemy.sql import visitors

from slate import models
from slate import schemas
from slate.models.estimate import TOO_LITTLE_HISTORY
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.issue import DECISION
from slate.models.record import Kind
from slate.models.worklog import PREFLIGHT
from slate.models.worklog import WORKLOG_STEPS
from slate.models.worklog import StepName
from slate.services.cost_amounts import COMPACTIONS
from slate.services.cost_amounts import COUNTED_KINDS
from slate.services.cost_amounts import HOURLY_SUM
from slate.services.cost_amounts import weighted_cost
from slate.services.issue_landing import HAS_LANDS_LINE
from slate.services.issue_landing import UNKNOWN
from slate.services.issue_landing import heavier
from slate.services.issue_landing import landing
from slate.services.open_records import is_open
from slate.services.record_reach import initiatives_reach
from slate.services.record_reach import reach_pairs
from slate.services.weights import WeightsInForce
from slate.services.weights import weights_in_force

logger = structlog.get_logger()

# The code's constants, which hold until a fit writes a set into `estimate_params`.
# The count of nearest completed records that stand behind one estimate.
NEAREST = 20
# What each difference adds to the distance between two records.
OTHER_TYPE = 1.0
OTHER_REPO = 1.0
OTHER_LANDING = 1.0
OTHER_MEMBERSHIP = 0.5
LENGTH_RATIO = 0.5
PATHS_RATIO = 0.5
# The session key holding the numbers of the records a transaction created, which its commit estimates.
NEW_RECORDS = 'estimates_new_records'
ESTIMATED_KINDS = (models.Issue, models.Initiative, models.Idea)
# The session key holding the numbers of the open issues whose likeness a transaction changed, or that
# it reopened, and of the ideas whose judged size it changed.
EDITED_RECORDS = 'estimates_edited_records'
# The session key holding the step each worklog a transaction opened performs, by its record's number.
STEP_OPENINGS = 'estimates_step_openings'
# The steps whose estimate of an initiative sums its issues', because design has drafted them by then.
SUMMED_STEPS: tuple[str, ...] = tuple(WORKLOG_STEPS[WORKLOG_STEPS.index(PREFLIGHT) :])
# The most estimates one upkeep finish draws, newest first. An estimate takes about 50 ms, so the
# finish stays near 10 s, under the slate CLI's 30 s request timeout, and later finishes draw the rest.
FIRST_ESTIMATES_PER_FINISH = 200
# How far the records holding compactions grow before an open issue's estimate is drawn again.
COUNTED_HISTORY_GROWTH = 2

type Amounts = dict[str, float]


@dataclass(frozen=True)
class ReferenceClassParams:
    """How a reference class is drawn: how many of the nearest stand behind an estimate, and what each difference adds to the distance.

    `id` names the fitted set in `estimate_params`, and is None for the code's constants.
    """

    nearest: int
    other_type: float
    other_repo: float
    other_landing: float
    other_membership: float
    length_ratio: float
    paths_ratio: float
    id: int | None = None


# Each constant a fit sets, in the order its search tries them.
PARAM_NAMES: tuple[str, ...] = tuple(each.name for each in fields(ReferenceClassParams) if each.name != 'id')


def code_params() -> ReferenceClassParams:
    """The code's constants, read when called, which hold while no fit has written a set."""
    return ReferenceClassParams(NEAREST, OTHER_TYPE, OTHER_REPO, OTHER_LANDING, OTHER_MEMBERSHIP, LENGTH_RATIO, PATHS_RATIO)


def fitted_params(row: models.EstimateParams) -> ReferenceClassParams:
    return ReferenceClassParams(**{name: getattr(row, name) for name in PARAM_NAMES}, id=row.id)


def newest_params(session: Session) -> models.EstimateParams | None:
    return session.scalars(select(models.EstimateParams).order_by(models.EstimateParams.id.desc()).limit(1)).first()


def params_in_force(session: Session) -> ReferenceClassParams:
    """The newest fitted set, or the code's constants where no fit has written one."""
    row = newest_params(session)
    return code_params() if row is None else fitted_params(row)


@dataclass(frozen=True)
class Likeness:
    """What makes two records alike, read from one record."""

    number: int
    kind: Kind
    type: str | None
    repos: frozenset[str]
    in_initiative: bool
    description_length: int
    paths: int
    promoted: bool
    completed: bool
    # How an issue lands, as `issue_landing` reads its description.
    lands: str = UNKNOWN
    # An initiative's issues, or an idea's judged size, which `reference_class` reads for a sized idea.
    issues: int | None = None


def halves(issue: Likeness) -> tuple[Likeness, Likeness]:
    """The issue split in two, each keeping its type, repos, landing and membership, with half its description length and half its paths."""
    first = replace(issue, description_length=issue.description_length // 2, paths=issue.paths // 2)
    return first, replace(issue, description_length=issue.description_length - first.description_length, paths=issue.paths - first.paths)


def merged(first: Likeness, second: Likeness) -> Likeness:
    """Two issues as one: the first's type, both repos, the heavier landing, and their description lengths and paths summed."""
    return replace(
        first,
        repos=first.repos | second.repos,
        in_initiative=first.in_initiative or second.in_initiative,
        description_length=first.description_length + second.description_length,
        paths=first.paths + second.paths,
        lands=heavier(first.lands, second.lands),
    )


@dataclass(frozen=True)
class IssueDifference:
    """One way two issues may differ, which adds the constant `weight` names to the distance between two that differ in it.

    Two issues are alike in it where their `traits` share a member, or where neither holds any.
    """

    weight: str
    traits: Callable[[Likeness], frozenset[object]]


@dataclass(frozen=True)
class SizeRatio:
    """A size two records may differ in, which adds the constant `weight` names times the log2 of the ratio of the sizes plus one."""

    weight: str
    size: Callable[[Likeness], int]
    # True where the size counts only between two issues.
    issues_only: bool


# Each difference and size that `distance_from` adds, in its order. `services/estimate_fit.py` reads every
# pair's differences and sizes from these same declarations, so a new one reaches each estimate and the fit together.
# An issue with no `Lands:` line reads `unknown`, so it sits nearer another without one.
ISSUE_DIFFERENCES = (
    IssueDifference('other_type', lambda like: frozenset({like.type})),
    IssueDifference('other_repo', lambda like: like.repos),
    IssueDifference('other_landing', lambda like: frozenset({like.lands})),
    IssueDifference('other_membership', lambda like: frozenset({like.in_initiative})),
)
SIZE_RATIOS = (
    SizeRatio('paths_ratio', lambda like: like.paths, issues_only=True),
    SizeRatio('length_ratio', lambda like: like.description_length, issues_only=False),
)


def shares_a_member(mine: frozenset[object], theirs: frozenset[object]) -> bool:
    """Two issues are alike in a difference where their traits meet, or where neither holds any, as two reaching no repo are."""
    return bool(mine & theirs) or (not mine and not theirs)


def distance_from(target: Likeness, params: ReferenceClassParams) -> Callable[[Likeness], float]:
    """How far each record sits from `target` under `params`, 0 for records alike in every way."""
    differences = [(getattr(params, each.weight), each.traits, each.traits(target)) for each in ISSUE_DIFFERENCES]
    ratios = [(getattr(params, each.weight), each.size, math.log2(each.size(target) + 1), each.issues_only) for each in SIZE_RATIOS]

    def far(other: Likeness) -> float:
        both_issues = target.kind == Kind.ISSUE and other.kind == Kind.ISSUE
        total = 0.0
        if both_issues:
            for weight, traits, mine in differences:
                total += weight * (not shares_a_member(mine, traits(other)))
        for weight, size, mine_logged, issues_only in ratios:
            if both_issues or not issues_only:
                total += weight * abs(mine_logged - math.log2(size(other) + 1))
        return total

    return far


def per_span_amounts(kinds: Collection[str]) -> Subquery:
    """Each worklog span's amount of each declared kind, and the first UTC hour it spent any, as `(span_id, kind, amount, first_hour)`."""
    declared = bindparam('declared_kinds', sorted(kinds), type_=ARRAY(Text))
    hourly = models.SpanHourAmount
    return (
        select(hourly.span_id, hourly.kind, HOURLY_SUM, func.min(hourly.spent_hour).label('first_hour'))
        .where(hourly.span_id.is_not(None), hourly.kind == any_(declared))
        .group_by(hourly.span_id, hourly.kind)
        .subquery('per_span')
    )


def by_number(rows: Iterable[Row], kinds: Collection[str], column: str = 'amount') -> dict[int, Amounts]:
    """`(number, kind, <column>)` rows as each number's amounts, leaving out a number that spent nothing."""
    amounts: dict[int, Amounts] = defaultdict(lambda: dict.fromkeys(kinds, 0.0))
    for row in rows:
        amounts[row.number][row.kind] = float(getattr(row, column))
    return {number: spent for number, spent in amounts.items() if any(spent.values())}


@dataclass(frozen=True)
class ReachSpending:
    """What each record's work spent over everything it reaches: in all, in its largest single session, and since when, by its number.

    `first_hour` is the first UTC hour that the record's work reported any amount, and
    `first_hour_of_kind` the first that any record's work reported each kind.
    """

    amounts: dict[int, Amounts]
    largest_session: dict[int, Amounts]
    first_hour: dict[int, dt.datetime] = field(default_factory=dict)
    first_hour_of_kind: dict[str, dt.datetime] = field(default_factory=dict)


def reach_spending(session: Session, kinds: Collection[str]) -> ReachSpending:
    """Each record's amount of each declared kind over everything its work reaches, summed and in its largest worklog span.

    A record that spent nothing is left out. Amounts are summed per span before the join. Postgres
    guesses the reach tree's rows forty times too high, and joined row by row it spills to disk. So
    one query reads both the sum and the largest span.
    """
    if not kinds:
        return ReachSpending({}, {})
    reach = reach_pairs().subquery('reach')
    per_span = per_span_amounts(kinds)
    rows = session.execute(
        select(
            reach.c.number,
            per_span.c.kind,
            func.sum(per_span.c.amount).label('amount'),
            func.max(per_span.c.amount).label('largest'),
            func.min(per_span.c.first_hour).label('first_hour'),
        )
        .select_from(reach)
        .join(models.Worklog, models.Worklog.record_number == reach.c.reached)
        .join(models.WorklogSpan, models.WorklogSpan.worklog_id == models.Worklog.id)
        .join(per_span, per_span.c.span_id == models.WorklogSpan.id)
        .group_by(reach.c.number, per_span.c.kind)
    ).all()
    first_hour: dict[int, dt.datetime] = {}
    first_hour_of_kind: dict[str, dt.datetime] = {}
    for row in rows:
        first_hour[row.number] = min(first_hour.get(row.number, row.first_hour), row.first_hour)
        first_hour_of_kind[row.kind] = min(first_hour_of_kind.get(row.kind, row.first_hour), row.first_hour)
    return ReachSpending(by_number(rows, kinds), by_number(rows, kinds, 'largest'), first_hour, first_hour_of_kind)


def reach_amounts(session: Session, kinds: Collection[str]) -> dict[int, Amounts]:
    """Each record's amount of each declared kind over everything its work reaches, by its number."""
    return reach_spending(session, kinds).amounts


def own_step_amounts(session: Session, kinds: Collection[str], numbers: Collection[int]) -> dict[int, Amounts]:
    """Each initiative's amount of each declared kind in its own worklogs alone, its steps rather than its issues, by its number."""
    if not kinds or not numbers:
        return {}
    per_span = per_span_amounts(kinds)
    rows = session.execute(
        select(models.Worklog.record_number.label('number'), per_span.c.kind, func.sum(per_span.c.amount).label('amount'))
        .join(models.WorklogSpan, models.WorklogSpan.worklog_id == models.Worklog.id)
        .join(per_span, per_span.c.span_id == models.WorklogSpan.id)
        .where(models.Worklog.record_number.in_(numbers))
        .group_by(models.Worklog.record_number, per_span.c.kind)
    ).all()
    return by_number(rows, kinds)


def of_each_issue(aggregate: ColumnElement[Any]) -> ScalarSelect[Any]:
    """An aggregate over each issue's footprint members, read beside the issue."""
    return select(aggregate).where(models.FootprintMember.issue_id == models.Issue.id).correlate(models.Issue).scalar_subquery()


# What `likenesses` reads of each issue: its repos and paths are every footprint member's.
ISSUE_LIKENESS = select(
    models.Issue.number,
    models.Issue.type,
    of_each_issue(func.array_agg(models.FootprintMember.repo)).label('repos'),
    models.Issue.initiative_id,
    models.Issue.status,
    func.coalesce(func.length(models.Issue.description), 0).label('length'),
    func.coalesce(of_each_issue(func.sum(func.cardinality(models.FootprintMember.paths))), 0).label('paths'),
    case((models.Issue.description.regexp_match(HAS_LANDS_LINE), models.Issue.description)).label('with_lands_line'),
)
# Each issue column that `ISSUE_LIKENESS` reads, so an edit that changes one writes a later estimate. The
# number and id never change, and the status only decides whether a record stands in the reference class.
# A footprint edit through the issue routes notes its issue by `note_footprint_edit`.
LIKENESS_COLUMNS: frozenset[str] = frozenset(
    element.key
    for selected in ISSUE_LIKENESS.selected_columns
    for element in visitors.iterate(selected)
    if isinstance(element, Column) and element.table is models.Issue.__table__
) - {'number', 'id', 'status'}


# Each initiative's issues that are its planned work, as a sized idea's count reads: a canceled one is
# not, and a decision spends nothing of its own.
INITIATIVE_ISSUES = (
    select(func.count())
    .where(models.Issue.initiative_id == models.Initiative.id, models.Issue.status != 'canceled', models.Issue.type != DECISION)
    .correlate(models.Initiative)
    .scalar_subquery()
)


def likenesses(session: Session, numbers: Collection[int] | None = None) -> dict[int, Likeness]:
    """What makes each issue, initiative and idea alike, by number: every one, or those `numbers` names."""
    promoted = set(session.scalars(select(models.Record.number).where(models.Record.promoted_ts.is_not(None))))
    found: dict[int, Likeness] = {}
    for row in session.execute(ISSUE_LIKENESS.where(models.Issue.number.in_(numbers) if numbers is not None else true())):
        found[row.number] = Likeness(
            row.number,
            Kind.ISSUE,
            row.type,
            frozenset(row.repos or ()),
            row.initiative_id is not None,
            row.length,
            row.paths,
            row.number in promoted,
            row.status == 'completed',
            landing(row.with_lands_line).kind,
        )
    initiatives = select(
        models.Initiative.number,
        models.Initiative.status,
        (func.length(models.Initiative.summary) + func.coalesce(func.length(models.Initiative.description), 0)).label('length'),
        INITIATIVE_ISSUES.label('issues'),
    )
    for row in session.execute(initiatives.where(models.Initiative.number.in_(numbers) if numbers is not None else true())):
        found[row.number] = Likeness(
            row.number,
            Kind.INITIATIVE,
            None,
            frozenset(),
            False,
            row.length,
            0,
            row.number in promoted,
            row.status == 'completed',
            issues=row.issues,
        )
    ideas = select(models.Idea.number, func.coalesce(func.length(models.Idea.description), 0).label('length'), models.Idea.size_issues)
    for row in session.execute(ideas.where(models.Idea.number.in_(numbers) if numbers is not None else true())):
        found[row.number] = Likeness(row.number, Kind.IDEA, None, frozenset(), False, row.length, 0, False, False, issues=row.size_issues)
    return found


@dataclass(frozen=True)
class Counted:
    """What the history holds of one counted kind, which a session reports only once its reporter counts it.

    `since` is the first UTC hour that any record's work reported the kind. A record whose work
    reported nothing before that hour is `measured`, so a missing amount on it is a real zero. A
    record whose work began earlier may have spent the kind unreported, so it stands behind no
    estimate of the kind. `holding` counts the records whose work holds a nonzero amount of it.
    """

    since: dt.datetime
    measured: frozenset[int]
    holding: int


@dataclass
class History:
    """What every estimate in one read draws on: the weights and constants, the kinds drawn, and the completed records and amounts."""

    weights: WeightsInForce
    completed: list[Likeness]
    amounts: dict[int, Amounts]
    largest_session: dict[int, Amounts] = field(default_factory=dict)
    # Each declared kind, and each counted kind that some record's work reported, in name order.
    kinds: tuple[str, ...] = ()
    counted: dict[str, Counted] = field(default_factory=dict)
    params: ReferenceClassParams = field(default_factory=code_params)


def read_history(session: Session, weights: WeightsInForce | None = None) -> History:
    """What the estimates draw on. A counted kind is drawn only from the records its reporter measured, never as a missing zero."""
    weights = weights or weights_in_force(session)
    params = params_in_force(session)
    spending = reach_spending(session, {*weights.kinds, *COUNTED_KINDS})
    counted = {
        kind: Counted(
            since,
            frozenset(number for number, first in spending.first_hour.items() if first >= since),
            sum(1 for spent in spending.amounts.values() if spent.get(kind)),
        )
        for kind in COUNTED_KINDS
        if (since := spending.first_hour_of_kind.get(kind)) is not None
    }
    completed = [like for like in likenesses(session).values() if like.completed and like.number in spending.amounts]
    kinds = tuple(sorted({*weights.kinds, *counted}))
    return History(weights, completed, spending.amounts, spending.largest_session, kinds, counted, params)


def reference_pool(history: History, target: Likeness) -> list[Likeness]:
    """The completed records an estimate of `target` may draw from: those of its kind, or those of an idea's judged size.

    An idea judged at one issue draws from the completed issues in no initiative, as its promotion
    to an issue would land. One judged at more draws from the completed initiatives. An idea not
    yet sized draws from the records promoted from one.
    """
    if target.kind != Kind.IDEA:
        return [like for like in history.completed if like.kind == target.kind]
    if target.issues is None:
        return [like for like in history.completed if like.promoted]
    if target.issues == 1:
        return [like for like in history.completed if like.kind == Kind.ISSUE and not like.in_initiative]
    return [like for like in history.completed if like.kind == Kind.INITIATIVE]


def issue_count_distance(target: Likeness) -> Callable[[Likeness], float]:
    """How far each initiative sits from an idea sized at several issues: the log2 of the ratio of their counts."""
    mine = math.log2(target.issues or 1)
    return lambda other: abs(mine - math.log2(max(other.issues or 1, 1)))


def reference_class(history: History, target: Likeness, kind: str | None = None) -> list[Likeness]:
    """The completed records an estimate of `target` draws from, nearest first, out of `reference_pool`.

    An idea sized at several issues stands nearest the initiatives whose issue counts come nearest its
    own. Named a counted `kind`, it draws only from the records whose work the kind's reporter measured.
    """
    pool = [like for like in reference_pool(history, target) if like.number != target.number]
    if kind in history.counted:
        measured = history.counted[kind].measured
        pool = [like for like in pool if like.number in measured]
    params = params_for(history, target)
    sized_past_one = target.kind == Kind.IDEA and (target.issues or 0) > 1
    far = issue_count_distance(target) if sized_past_one else distance_from(target, params)
    return heapq.nsmallest(params.nearest, pool, key=lambda like: (far(like), -like.number))


def params_for(history: History, target: Likeness) -> ReferenceClassParams:
    """The set an estimate of `target` draws with: the fitted set for an issue, and the code's constants for any other kind.

    A fit scores only issues, so a fitted set holds no evidence about an initiative or an idea.
    """
    return history.params if target.kind == Kind.ISSUE else code_params()


def deciles(values: list[float]) -> tuple[float, float, float]:
    cuts = statistics.quantiles(values, n=10, method='inclusive')
    return cuts[0], cuts[4], cuts[8]


def compactions_session_p50(history: History, target: Likeness) -> float | None:
    """The p50 compactions in the largest session of the measured records nearest `target`, or None under too few of them."""
    if COMPACTIONS not in history.counted:
        return None
    like = reference_class(history, target, COMPACTIONS)
    if len(like) < TOO_LITTLE_HISTORY:
        return None
    return deciles([history.largest_session.get(record.number, {}).get(COMPACTIONS, 0.0) for record in like])[1]


def draft_estimate(history: History, target: Likeness, first: bool, amounts: Mapping[int, Amounts] | None = None) -> models.RecordEstimate:
    """An estimate of `target` from the history, not yet added to any session.

    `amounts` replaces what each record in the reference class spent, as an initiative's own steps do.
    Such an estimate leaves each kind's session percentiles null, because the history's largest
    sessions are of the records' whole reach. An issue's estimate keeps each half's compactions.
    """
    like = reference_class(history, target)
    spent = history.amounts if amounts is None else amounts
    largest = history.largest_session if amounts is None else None
    estimate = models.RecordEstimate(
        record_number=target.number,
        first=first,
        record_kind=target.kind,
        weights_id=history.weights.id,
        params_id=params_for(history, target).id,
        unit=history.weights.unit,
        like_numbers=[record.number for record in like],
        history_records_with_compactions=history.counted[COMPACTIONS].holding if COMPACTIONS in history.counted else None,
    )
    if len(like) < TOO_LITTLE_HISTORY:
        return estimate
    estimate.cost_p10, estimate.cost_p50, estimate.cost_p90 = deciles(
        [weighted_cost(spent.get(record.number, {}), history.weights.kinds) for record in like]
    )
    for kind in history.kinds:
        drawn = like if kind not in history.counted else reference_class(history, target, kind)
        if len(drawn) < TOO_LITTLE_HISTORY:
            continue
        values = [spent.get(record.number, {}).get(kind, 0.0) for record in drawn]
        p10, p50, p90 = deciles(values)
        estimated = models.RecordEstimateKind(kind=kind, p10=p10, p50=p50, p90=p90, records_with_it=sum(1 for value in values if value))
        if largest is not None:
            estimated.session_p10, estimated.session_p50, estimated.session_p90 = deciles(
                [largest.get(record.number, {}).get(kind, 0.0) for record in drawn]
            )
        estimate.kinds.append(estimated)
    if target.kind == Kind.ISSUE and largest is not None:
        first_half, second_half = (compactions_session_p50(history, half) for half in halves(target))
        if first_half is not None and second_half is not None:
            estimate.compactions_session_p50_of_halves = [first_half, second_half]
    return estimate


def write_estimates(session: Session, numbers: Collection[int], history: History | None = None) -> list[models.RecordEstimate]:
    """Estimate each record `numbers` names, first where it has none and later where it has one."""
    targets = likenesses(session, numbers)
    if not targets:
        return []
    history = history or read_history(session)
    estimated = set(session.scalars(select(models.RecordEstimate.record_number).where(models.RecordEstimate.record_number.in_(targets))))
    drafts = [draft_estimate(history, target, first=target.number not in estimated) for target in targets.values()]
    session.add_all(drafts)
    session.flush()
    logger.info('records_estimated', records=len(drafts), weights=history.weights.id, reference=len(history.completed))
    return drafts


def issues_to_sum(session: Session, initiative: int) -> list[int]:
    """The initiative's root issues, which its summed estimate adds, leaving out decision and canceled issues.

    An issue's recorded cost reaches every issue under it, so a child under a summed parent would
    count twice. A decision issue spends nothing of its own, and a canceled one is not planned work.
    """
    initiative_id = select(models.Initiative.id).where(models.Initiative.number == initiative).scalar_subquery()
    rows = session.execute(
        select(models.Issue.id, models.Issue.number, models.Issue.parent_id).where(
            models.Issue.initiative_id == initiative_id, models.Issue.type != DECISION, models.Issue.status != 'canceled'
        )
    ).all()
    summed = {row.id for row in rows}
    return sorted(row.number for row in rows if row.parent_id not in summed)


def sum_estimates(own: models.RecordEstimate, step: str, issues: list[models.RecordEstimate]) -> models.RecordEstimate | None:
    """The initiative's estimate as its own steps' plus each issue's, each of p10, p50 and p90 kind by kind.

    None where its own steps, or every issue, has too little history. The sum keeps the own steps'
    reference class as its `like_numbers`, and their counts as each kind's `records_with_it`. Its
    `params_id` names the set its issues drew with, because the own steps draw with the code's constants.
    """
    counted = [estimate for estimate in issues if estimate.cost_p50 is not None]
    if own.cost_p50 is None or not counted:
        return None
    parts = [own, *counted]
    estimate = models.RecordEstimate(
        record_number=own.record_number,
        first=own.first,
        record_kind=own.record_kind,
        step=step,
        weights_id=own.weights_id,
        params_id=counted[0].params_id,
        unit=own.unit,
        like_numbers=list(own.like_numbers),
        summed_issues=[issue.record_number for issue in counted],
        cost_p10=sum(part.cost_p10 or 0.0 for part in parts),
        cost_p50=sum(part.cost_p50 or 0.0 for part in parts),
        cost_p90=sum(part.cost_p90 or 0.0 for part in parts),
    )
    by_issue = [{kind.kind: kind for kind in issue.kinds} for issue in counted]
    for own_kind in own.kinds:
        same = [kinds[own_kind.kind] for kinds in by_issue if own_kind.kind in kinds]
        estimate.kinds.append(
            models.RecordEstimateKind(
                kind=own_kind.kind,
                p10=own_kind.p10 + sum(kind.p10 for kind in same),
                p50=own_kind.p50 + sum(kind.p50 for kind in same),
                p90=own_kind.p90 + sum(kind.p90 for kind in same),
                records_with_it=own_kind.records_with_it,
            )
        )
    return estimate


def without_its_own_work(session: Session, history: History, initiative: int) -> History:
    """The history with every record that the initiative's work reaches left out, so its estimate never learns from its own outcome."""
    its_initiative = select(models.Initiative.id).where(models.Initiative.number == initiative)
    reached = set(session.scalars(select(models.Record.number).where(initiatives_reach(its_initiative, models.Record.number))))
    return replace(history, completed=[like for like in history.completed if like.number not in reached])


def write_step_estimates(session: Session, openings: Mapping[int, str], history: History | None = None) -> list[models.RecordEstimate]:
    """Write a later estimate of each initiative in `openings`, marked with the step its new worklog opens.

    Where the initiative's latest estimate already carries that step, it writes none. From preflight
    on, each root issue is estimated again, and the estimate adds those to the initiative's own
    steps, drawn from the nearest completed initiatives' own worklogs. Where either part has too
    little history, the estimate is drawn whole from the nearest completed initiatives, as at shape
    and design. No part draws on a record that the initiative's work reaches.
    """
    initiatives = set(session.scalars(select(models.Initiative.number).where(models.Initiative.number.in_(openings))))
    if not initiatives:
        return []
    latest = latest_estimates(session, initiatives)
    due = {number: openings[number] for number in initiatives if number not in latest or latest[number].step != openings[number]}
    if not due:
        return []
    history = history or read_history(session)
    targets = likenesses(session, due)
    own_steps: dict[int, Amounts] = {}
    if any(step in SUMMED_STEPS for step in due.values()):
        completed = [like.number for like in history.completed if like.kind == Kind.INITIATIVE]
        own_steps = own_step_amounts(session, history.kinds, completed)
    written: list[models.RecordEstimate] = []
    for number, step in sorted(due.items()):
        first = number not in latest
        before = without_its_own_work(session, history, number)
        estimate = None
        if step in SUMMED_STEPS and (issues := issues_to_sum(session, number)):
            own = draft_estimate(before, targets[number], first=first, amounts=own_steps)
            estimate = sum_estimates(own, step, write_estimates(session, issues, before))
        if estimate is None:
            estimate = draft_estimate(before, targets[number], first=first)
            estimate.step = step
        session.add(estimate)
        written.append(estimate)
        logger.info('step_estimated', record=number, step=step, summed_issues=estimate.summed_issues, cost_p50=estimate.cost_p50)
    session.flush()
    return written


def open_records_missing_an_estimate(session: Session, limit: int, history: History) -> list[int]:
    """Each open issue, initiative and idea that holds no estimate, newest first, up to `limit`.

    An open issue whose latest estimate has a kind with no session percentiles counts too, because
    the size gate prices them. So does one whose latest estimate drew on half as many records
    holding compactions as the history holds now, or on none. A backfill of compactions then draws
    each such estimate again, and steady growth draws it again only each time the count doubles.
    """
    estimated = select(models.RecordEstimate.record_number)
    kinds = [
        select(model.number).where(is_open(kind), model.number.not_in(estimated))
        for model, kind in ((models.Issue, Kind.ISSUE), (models.Initiative, Kind.INITIATIVE), (models.Idea, Kind.IDEA))
    ]
    latest = select(func.max(models.RecordEstimate.id)).group_by(models.RecordEstimate.record_number)
    without_sessions = (
        select(models.RecordEstimate.record_number)
        .join(models.RecordEstimateKind, models.RecordEstimateKind.estimate_id == models.RecordEstimate.id)
        .where(models.RecordEstimate.id.in_(latest), models.RecordEstimateKind.session_p50.is_(None))
    )
    kinds.append(select(models.Issue.number).where(is_open(Kind.ISSUE), models.Issue.number.in_(without_sessions)))
    if (counted := history.counted.get(COMPACTIONS)) is not None and counted.holding:
        drawn_on = models.RecordEstimate.history_records_with_compactions
        outgrown = select(models.RecordEstimate.record_number).where(
            models.RecordEstimate.id.in_(latest), or_(drawn_on.is_(None), drawn_on * COUNTED_HISTORY_GROWTH <= counted.holding)
        )
        kinds.append(select(models.Issue.number).where(is_open(Kind.ISSUE), models.Issue.number.in_(outgrown)))
    missing = union_all(*kinds).subquery('missing')
    return list(session.scalars(select(missing.c.number).order_by(missing.c.number.desc()).limit(limit)))


def write_missing_estimates(session: Session) -> list[int]:
    """Estimate each record that `open_records_missing_an_estimate` names, up to `FIRST_ESTIMATES_PER_FINISH`, and answer their numbers.

    A failure costs only these estimates, as the listener's does, and answers none.
    """
    history = read_history(session)
    numbers = open_records_missing_an_estimate(session, FIRST_ESTIMATES_PER_FINISH, history)
    if not numbers:
        return []
    try:
        with session.begin_nested():
            write_estimates(session, numbers, history)
    except Exception:  # an estimate only orders work, so its failure never fails the pass that writes it
        logger.exception('records_estimate_failed', records=numbers)
        return []
    return numbers


def latest_estimates(session: Session, numbers: Collection[int] | None = None) -> dict[int, models.RecordEstimate]:
    """Each record's latest estimate, by its number: every record's, or those `numbers` names."""
    latest = (
        select(func.max(models.RecordEstimate.id))
        .where(models.RecordEstimate.record_number.in_(numbers) if numbers is not None else true())
        .group_by(models.RecordEstimate.record_number)
    )
    rows = session.scalars(select(models.RecordEstimate).where(models.RecordEstimate.id.in_(latest))).all()
    return {row.record_number: row for row in rows}


def estimate_view(estimate: models.RecordEstimate) -> schemas.Estimate:
    return schemas.Estimate(
        id=estimate.id,
        first=estimate.first,
        estimated_ts=estimate.estimated_ts,
        record_kind=estimate.record_kind,
        step=cast(StepName | None, estimate.step),
        unit=estimate.unit,
        weights_id=estimate.weights_id,
        params_id=estimate.params_id,
        records_like_it=estimate.records_like_it,
        like_numbers=list(estimate.like_numbers),
        summed_issues=list(estimate.summed_issues) if estimate.summed_issues is not None else None,
        too_little_history=estimate.cost_p50 is None,
        cost_p10=estimate.cost_p10,
        cost_p50=estimate.cost_p50,
        cost_p90=estimate.cost_p90,
        kinds=[
            schemas.KindEstimate(
                kind=kind.kind,
                p10=kind.p10,
                p50=kind.p50,
                p90=kind.p90,
                records_with_it=kind.records_with_it,
                session_p10=kind.session_p10,
                session_p50=kind.session_p50,
                session_p90=kind.session_p90,
            )
            for kind in estimate.kinds
        ],
        compactions_session_p50_of_halves=(
            list(estimate.compactions_session_p50_of_halves) if estimate.compactions_session_p50_of_halves is not None else None
        ),
        history_records_with_compactions=estimate.history_records_with_compactions,
    )


def estimates_by_record(session: Session, numbers: Collection[int]) -> dict[int, schemas.RecordEstimates]:
    """Each record's first and latest estimates, and every estimate oldest first, by its number, for each of `numbers` that has one.

    One query reads every estimate of every record named, so a list composes its page's estimates at once.
    """
    estimates = session.scalars(
        select(models.RecordEstimate)
        .where(models.RecordEstimate.record_number.in_(numbers))
        .order_by(models.RecordEstimate.record_number, models.RecordEstimate.id)
    ).all()
    series: dict[int, list[schemas.Estimate]] = {}
    for estimate in estimates:
        series.setdefault(estimate.record_number, []).append(estimate_view(estimate))
    return {
        number: schemas.RecordEstimates(
            first=next((view for view in views if view.first), views[0]), latest=views[-1], count=len(views), series=views
        )
        for number, views in series.items()
    }


def record_estimates(session: Session, number: int) -> schemas.RecordEstimates | None:
    """A record's first and latest estimates, and every estimate oldest first, or None where it has none."""
    return estimates_by_record(session, [number]).get(number)


def likeness_changed(issue: models.Issue) -> bool:
    return any(get_history(issue, column).has_changes() for column in LIKENESS_COLUMNS)


def note_footprint_edit(session: Session, issue: models.Issue) -> None:
    """Note an open issue whose declared members an issue route changed, so the commit writes a later estimate."""
    if not issue.is_closed:
        session.info.setdefault(EDITED_RECORDS, set()).add(issue.number)


def reopened(issue: models.Issue) -> bool:
    return any(status in CLOSED_ISSUE_STATUSES for status in get_history(issue, 'status').deleted)


@event.listens_for(Session, 'after_flush')
def note_records_to_estimate(session: Session, _flush_context: UOWTransaction) -> None:
    """Note what the commit estimates: each record the flush inserted, and each step a worklog it inserted opens.

    It notes each open issue whose likeness the flush changed, or that it reopened, and each idea
    whose judged size it changed, too. After a flush, `session.dirty` and each attribute's history
    still read as they did before it.
    """
    created = {record.number for record in session.new if isinstance(record, ESTIMATED_KINDS)}
    if created:
        session.info.setdefault(NEW_RECORDS, set()).update(created)
    edited = {
        record.number
        for record in session.dirty
        if (isinstance(record, models.Issue) and not record.is_closed and (likeness_changed(record) or reopened(record)))
        or (isinstance(record, models.Idea) and get_history(record, 'size_issues').has_changes())
    }
    if edited:
        session.info.setdefault(EDITED_RECORDS, set()).update(edited)
    opened = {
        worklog.record_number: worklog.step for worklog in session.new if isinstance(worklog, models.Worklog) and worklog.step is not None
    }
    if opened:
        session.info.setdefault(STEP_OPENINGS, {}).update(opened)


@event.listens_for(Session, 'before_commit')
def estimate_noted_records(session: Session) -> None:
    session.flush()
    numbers = session.info.pop(NEW_RECORDS, set()) | session.info.pop(EDITED_RECORDS, set())
    openings = session.info.pop(STEP_OPENINGS, None)
    if numbers:
        try:
            with session.begin_nested():
                write_estimates(session, numbers)
        except Exception:  # an estimate only orders work, so its failure costs the estimate and never the create or the edit
            logger.exception('records_estimate_failed', records=sorted(numbers))
    if openings:
        try:
            with session.begin_nested():
                write_step_estimates(session, openings)
        except Exception:  # an estimate only orders work, so its failure never fails the move to the step
            logger.exception('step_estimate_failed', records=sorted(openings))


@event.listens_for(Session, 'after_rollback')
def forget_noted_records(session: Session) -> None:
    session.info.pop(NEW_RECORDS, None)
    session.info.pop(EDITED_RECORDS, None)
    session.info.pop(STEP_OPENINGS, None)
