"""Each record's cost estimate: p10, p50 and p90 per declared kind, drawn from the completed records nearest it.

A record's recorded cost is the amount of each declared kind spent in its worklogs, and in those of
every record its work reaches, as `services/record_reach.py` reaches them. The amounts come from
each message's tokens, so a declared kind named for a token kind (`uncached_input`, `cache_write`,
`cache_read`, `output`) reads that column, and any other kind reads nothing yet. A completed
record with no amount in any declared kind has no recorded cost and stands behind no estimate.

The reference class is the completed records of the same kind, or for an idea the completed
records promoted from one. Each is scored by how far it sits from the record: type, repo and
initiative membership count whole steps, and description length and paths named count the log2 of
their ratio. The `NEAREST` closest stand behind the estimate. Under `TOO_LITTLE_HISTORY` of them,
the estimate keeps their numbers and no percentiles.

A record's first estimate is written as the transaction creating it commits, by a listener, so
every path creating a record writes one. A promotion's new kind writes a later one beside it.
`docs/weights.md` says why the estimate never reaches budget admission or a worker's brief.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

import structlog
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy.orm import Session
from sqlalchemy.orm import UOWTransaction

from slate import models
from slate import schemas
from slate.models.estimate import TOO_LITTLE_HISTORY
from slate.models.record import Kind
from slate.services.weights import WeightsInForce
from slate.services.weights import weights_in_force

logger = structlog.get_logger()

# Each token kind `message_tokens` counts, as a declared kind names it, and the column holding it.
TOKEN_COLUMNS = {
    'uncached_input': models.MessageTokens.uncached_input_tokens,
    'cache_write': models.MessageTokens.cache_write_tokens,
    'cache_read': models.MessageTokens.cache_read_tokens,
    'output': models.MessageTokens.output_tokens,
}
# The count of nearest completed records that stand behind one estimate.
NEAREST = 20
# What each difference adds to the distance between two records.
OTHER_TYPE = 1.0
OTHER_REPO = 1.0
OTHER_MEMBERSHIP = 0.5
LENGTH_RATIO = 0.5
PATHS_RATIO = 0.5
# The session key holding the numbers of the records a transaction created, which its commit estimates.
NEW_RECORDS = 'estimates_new_records'
ESTIMATED_KINDS = (models.Issue, models.Initiative, models.Idea)

type Amounts = dict[str, float]


@dataclass(frozen=True)
class Likeness:
    """What makes two records alike, read from one record."""

    number: int
    kind: Kind
    type: str | None
    repo: str | None
    in_initiative: bool
    description_length: int
    paths: int
    promoted: bool
    completed: bool


def distance(target: Likeness, other: Likeness) -> float:
    """How far `other` sits from `target`, 0 for records alike in every way."""
    far = 0.0
    if target.kind == Kind.ISSUE and other.kind == Kind.ISSUE:
        far += OTHER_TYPE * (target.type != other.type)
        far += OTHER_REPO * (target.repo != other.repo)
        far += OTHER_MEMBERSHIP * (target.in_initiative != other.in_initiative)
        far += PATHS_RATIO * abs(math.log2((target.paths + 1) / (other.paths + 1)))
    far += LENGTH_RATIO * abs(math.log2((target.description_length + 1) / (other.description_length + 1)))
    return far


def own_amounts(session: Session, kinds: Collection[str]) -> dict[int, Amounts]:
    """Each record's amount of each declared token kind, spent in its own worklogs, by its number."""
    columns = {kind: TOKEN_COLUMNS[kind] for kind in kinds if kind in TOKEN_COLUMNS}
    if not columns:
        return {}
    rows = session.execute(
        select(models.Worklog.record_number, *(func.sum(column).label(kind) for kind, column in columns.items()))
        .select_from(models.MessageTokens)
        .join(models.WorklogSpan, models.MessageTokens.span_id == models.WorklogSpan.id)
        .join(models.Worklog, models.Worklog.id == models.WorklogSpan.worklog_id)
        .group_by(models.Worklog.record_number)
    ).all()
    return {row.record_number: {kind: float(getattr(row, kind) or 0) for kind in columns} for row in rows}


@dataclass
class WorkTree:
    """Which records each record's work reaches: an issue its tree, an initiative its issues' trees, an idea itself."""

    children: dict[UUID, list[UUID]]
    issue_numbers: dict[UUID, int]
    initiative_issues: dict[int, list[UUID]]

    def issue_tree(self, roots: Iterable[UUID]) -> set[int]:
        reached: set[int] = set()
        seen: set[UUID] = set()
        stack = list(roots)
        while stack:
            issue_id = stack.pop()
            if issue_id in seen:
                continue
            seen.add(issue_id)
            reached.add(self.issue_numbers[issue_id])
            stack.extend(self.children.get(issue_id, []))
        return reached


def read_work_tree(session: Session) -> WorkTree:
    children: dict[UUID, list[UUID]] = defaultdict(list)
    issue_numbers: dict[UUID, int] = {}
    initiative_issues: dict[int, list[UUID]] = defaultdict(list)
    initiative_numbers: dict[UUID, int] = {
        row.id: row.number for row in session.execute(select(models.Initiative.id, models.Initiative.number))
    }
    for issue_id, number, parent_id, initiative_id in session.execute(
        select(models.Issue.id, models.Issue.number, models.Issue.parent_id, models.Issue.initiative_id)
    ):
        issue_numbers[issue_id] = number
        if parent_id is not None:
            children[parent_id].append(issue_id)
        if initiative_id is not None:
            initiative_issues[initiative_numbers[initiative_id]].append(issue_id)
    return WorkTree(children, issue_numbers, initiative_issues)


def reach_amounts(session: Session, kinds: Collection[str], tree: WorkTree | None = None) -> dict[int, Amounts]:
    """Each record's amounts over everything its work reaches, by its number. A record that spent nothing is left out."""
    own = own_amounts(session, kinds)
    if not own:
        return {}
    tree = tree or read_work_tree(session)
    by_number = {number: issue_id for issue_id, number in tree.issue_numbers.items()}

    def summed(numbers: Iterable[int]) -> Amounts:
        total: Amounts = defaultdict(float)
        for number in numbers:
            for kind, amount in own.get(number, {}).items():
                total[kind] += amount
        return dict(total)

    amounts = {number: dict(spent) for number, spent in own.items()}
    for number, issue_id in by_number.items():
        reached = tree.issue_tree([issue_id])
        if len(reached) > 1:
            amounts[number] = summed(reached)
    for number, issue_ids in tree.initiative_issues.items():
        amounts[number] = summed({number} | tree.issue_tree(issue_ids))
    return {number: spent for number, spent in amounts.items() if any(spent.values())}


def weighted(amounts: Mapping[str, float], weights: Mapping[str, float]) -> float:
    return sum(weights.get(kind, 0.0) * amount for kind, amount in amounts.items())


def likenesses(session: Session, numbers: Collection[int] | None = None) -> dict[int, Likeness]:
    """What makes each issue, initiative and idea alike, by number: every one, or those `numbers` names."""
    promoted = set(session.scalars(select(models.Record.number).where(models.Record.promoted_ts.is_not(None))))
    found: dict[int, Likeness] = {}
    issues = select(
        models.Issue.number,
        models.Issue.type,
        models.Issue.repo,
        models.Issue.initiative_id,
        models.Issue.status,
        func.coalesce(func.length(models.Issue.description), 0).label('length'),
        func.cardinality(models.Issue.paths).label('paths'),
    )
    for row in session.execute(issues.where(models.Issue.number.in_(numbers) if numbers is not None else true())):
        found[row.number] = Likeness(
            row.number,
            Kind.ISSUE,
            row.type,
            row.repo,
            row.initiative_id is not None,
            row.length,
            row.paths,
            row.number in promoted,
            row.status == 'completed',
        )
    initiatives = select(
        models.Initiative.number,
        models.Initiative.status,
        (func.length(models.Initiative.summary) + func.coalesce(func.length(models.Initiative.description), 0)).label('length'),
    )
    for row in session.execute(initiatives.where(models.Initiative.number.in_(numbers) if numbers is not None else true())):
        found[row.number] = Likeness(
            row.number, Kind.INITIATIVE, None, None, False, row.length, 0, row.number in promoted, row.status == 'completed'
        )
    ideas = select(models.Idea.number, func.coalesce(func.length(models.Idea.description), 0).label('length'))
    for row in session.execute(ideas.where(models.Idea.number.in_(numbers) if numbers is not None else true())):
        found[row.number] = Likeness(row.number, Kind.IDEA, None, None, False, row.length, 0, False, False)
    return found


@dataclass
class History:
    """What every estimate in one read draws on: the weights, the completed records with a recorded cost, and their amounts."""

    weights: WeightsInForce
    completed: list[Likeness]
    amounts: dict[int, Amounts]


def read_history(session: Session, weights: WeightsInForce | None = None, tree: WorkTree | None = None) -> History:
    weights = weights or weights_in_force(session)
    amounts = reach_amounts(session, weights.kinds, tree)
    completed = [like for like in likenesses(session).values() if like.completed and like.number in amounts]
    return History(weights, completed, amounts)


def reference_class(history: History, target: Likeness) -> list[Likeness]:
    """The completed records an estimate of `target` draws from, nearest first. An idea draws from records promoted from one."""
    if target.kind == Kind.IDEA:
        pool = [like for like in history.completed if like.promoted]
    else:
        pool = [like for like in history.completed if like.kind == target.kind]
    pool = [like for like in pool if like.number != target.number]
    return sorted(pool, key=lambda like: (distance(target, like), -like.number))[:NEAREST]


def deciles(values: list[float]) -> tuple[float, float, float]:
    cuts = statistics.quantiles(values, n=10, method='inclusive')
    return cuts[0], cuts[4], cuts[8]


def draft_estimate(history: History, target: Likeness, first: bool) -> models.RecordEstimate:
    """An estimate of `target` from the history, not yet added to any session."""
    like = reference_class(history, target)
    estimate = models.RecordEstimate(
        record_number=target.number,
        first=first,
        record_kind=target.kind,
        weights_id=history.weights.id,
        unit=history.weights.unit,
        like_numbers=[record.number for record in like],
    )
    if len(like) < TOO_LITTLE_HISTORY:
        return estimate
    estimate.cost_p10, estimate.cost_p50, estimate.cost_p90 = deciles(
        [weighted(history.amounts[record.number], history.weights.kinds) for record in like]
    )
    for kind in sorted(history.weights.kinds):
        values = [history.amounts[record.number].get(kind, 0.0) for record in like]
        p10, p50, p90 = deciles(values)
        estimate.kinds.append(
            models.RecordEstimateKind(kind=kind, p10=p10, p50=p50, p90=p90, records_with_it=sum(1 for value in values if value))
        )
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
        unit=estimate.unit,
        weights_id=estimate.weights_id,
        records_like_it=estimate.records_like_it,
        like_numbers=list(estimate.like_numbers),
        too_little_history=estimate.cost_p50 is None,
        cost_p10=estimate.cost_p10,
        cost_p50=estimate.cost_p50,
        cost_p90=estimate.cost_p90,
        kinds=[
            schemas.KindEstimate(kind=kind.kind, p10=kind.p10, p50=kind.p50, p90=kind.p90, records_with_it=kind.records_with_it)
            for kind in estimate.kinds
        ],
    )


def record_estimates(session: Session, number: int) -> schemas.RecordEstimates | None:
    """A record's first and latest estimates, or None where it has none."""
    estimates = session.scalars(
        select(models.RecordEstimate).where(models.RecordEstimate.record_number == number).order_by(models.RecordEstimate.id)
    ).all()
    if not estimates:
        return None
    first = next((estimate for estimate in estimates if estimate.first), estimates[0])
    return schemas.RecordEstimates(first=estimate_view(first), latest=estimate_view(estimates[-1]), count=len(estimates))


@event.listens_for(Session, 'after_flush')
def note_new_records(session: Session, _flush_context: UOWTransaction) -> None:
    """Note the number of each issue, initiative and idea the flush inserted, which the commit estimates."""
    created = {record.number for record in session.new if isinstance(record, ESTIMATED_KINDS)}
    if created:
        session.info.setdefault(NEW_RECORDS, set()).update(created)


@event.listens_for(Session, 'before_commit')
def estimate_new_records(session: Session) -> None:
    session.flush()
    numbers = session.info.pop(NEW_RECORDS, None)
    if numbers:
        write_estimates(session, numbers)


@event.listens_for(Session, 'after_rollback')
def forget_new_records(session: Session) -> None:
    session.info.pop(NEW_RECORDS, None)
