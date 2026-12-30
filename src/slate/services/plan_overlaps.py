"""Which plans change the same files, read from the paths every open issue of each one names, ready or blocked.

An issue names paths in each repo its footprint reaches, so its paths are the union across its
members. `issue_paths.py` says when two paths overlap. A plan is an initiative's open issues, so the issues
of a plan sitting behind its edges count as much as its ready ones. Two plans share each path that
`meeting` returns in either direction, on a repo both name, written `<repo>:<path>`. Both
directions count, because a directory on one side meets several files on the other.
`slate next`, an initiative's hold, a write naming an issue's footprint, the upkeep brief and the
plans tab of `slate tui` read this, so they name the same paths.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.footprint_member import FOOTPRINT_ORDER
from slate.models.footprint_member import FootprintMember as Member
from slate.models.record import Kind
from slate.services.claim_views import live_claims_on_every_record
from slate.services.held_plans import held_plans
from slate.services.initiatives import work_order
from slate.services.issue_paths import meeting
from slate.services.open_records import is_open
from slate.services.record_pursuits import filtered_pursuit
from slate.services.record_pursuits import in_pursuit
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

# How many unclaimed initiatives the default cut of shared paths takes after the claimed ones.
NEXT_IN_ORDER = 10


@dataclass(frozen=True)
class PathIssue:
    """An open issue naming paths: its initiative's number where it has one, and each footprint member naming any, as `(repo, paths)`."""

    number: int
    title: str
    initiative: int | None
    members: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def repos(self) -> frozenset[str]:
        return frozenset(repo for repo, _ in self.members)


def open_issues_naming_paths(session: Session, repos: Collection[str] | None = None) -> list[PathIssue]:
    """Every open issue naming paths, or, given `repos`, each one naming paths in any of them, holding those members alone."""
    query = (
        select(models.Issue.number, models.Issue.title, models.Initiative.number, Member.repo, Member.paths)
        .join(Member, Member.issue_id == models.Issue.id)
        .outerjoin(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
        .where(is_open(Kind.ISSUE), Member.paths != [])
        .order_by(models.Issue.number, *FOOTPRINT_ORDER)
    )
    if repos is not None:
        query = query.where(Member.repo.in_(repos))
    found: dict[int, PathIssue] = {}
    for number, title, initiative, repo, paths in session.execute(query).all():
        held = found.get(number)
        members = (*held.members, (repo, tuple(paths))) if held is not None else ((repo, tuple(paths)),)
        found[number] = PathIssue(number, title, initiative, members)
    return list(found.values())


def paths_by_repo(issues: Iterable[PathIssue]) -> dict[str, set[str]]:
    by_repo: dict[str, set[str]] = defaultdict(set)
    for issue in issues:
        for repo, paths in issue.members:
            by_repo[repo].update(paths)
    return by_repo


def shared_paths(mine: Iterable[PathIssue], theirs: Iterable[PathIssue]) -> list[str]:
    """Each `<repo>:<path>` that `meeting` returns in either direction between two sets of issues."""
    own, other = paths_by_repo(mine), paths_by_repo(theirs)
    shared: set[str] = set()
    for repo in own.keys() & other.keys():
        shared.update(f'{repo}:{path}' for path in meeting(own[repo], other[repo]))
        shared.update(f'{repo}:{path}' for path in meeting(other[repo], own[repo]))
    return sorted(shared)


def issue_pairs(mine: Iterable[PathIssue], theirs: Iterable[PathIssue]) -> list[tuple[PathIssue, PathIssue, list[str]]]:
    """Each issue of `mine` beside each other issue of `theirs` that it shares paths with, and the paths they share."""
    theirs = list(theirs)
    return [
        (own, other, paths) for own in mine for other in theirs if own.number != other.number and (paths := shared_paths([own], [other]))
    ]


def warn_open_issues_sharing_paths(session: Session, issue: models.Issue, effects: WriteEffects) -> None:
    """Warn of each other open issue that names a path `issue` names, claimed or not, ready or blocked.

    The issue's own paths come from the footprint it holds rather than from the query, because its
    row may hold changes not yet flushed.
    """
    members = tuple((member.repo, tuple(member.paths)) for member in issue.footprint if member.paths)
    if issue.is_closed or not members:
        return
    mine = PathIssue(issue.number, issue.title, None, members)
    for other in open_issues_naming_paths(session, mine.repos):
        if other.number != mine.number and (paths := shared_paths([mine], [other])):
            effects.warn(
                WriteEffectCode.OPEN_ISSUES_SHARING_PATHS,
                f'#{other.number} {other.title!r}, an open issue, shares {", ".join(paths)} with #{mine.number}.',
                other.number,
            )


@dataclass(frozen=True)
class HeldWork:
    """Held work as plans compare against it: each claimed initiative's open issues, and each other claimed issue alone."""

    plans: dict[int, list[PathIssue]]
    issues: dict[int, PathIssue]
    claims: dict[int, models.Claim]


def held_work(session: Session, held: Mapping[int, models.Claim], issues: Iterable[PathIssue]) -> HeldWork:
    """`held` is every live claim by record number. An issue in a claimed plan counts as that plan's."""
    issues = list(issues)
    of_plan: dict[int, list[PathIssue]] = defaultdict(list)
    for issue in issues:
        if issue.initiative is not None:
            of_plan[issue.initiative].append(issue)
    initiatives = set(session.scalars(select(models.Initiative.number).where(models.Initiative.number.in_(list(held)))))
    plan_held = held_plans(session, held)
    plans = {number: of_plan.get(number, []) for number in initiatives}
    alone = {
        issue.number: issue
        for issue in issues
        if issue.number in held and issue.initiative not in initiatives and issue.number not in plan_held
    }
    return HeldWork(plans=plans, issues=alone, claims=dict(held))


OverlapKind = Literal['issue', 'initiative']


@dataclass(frozen=True)
class PlanOverlap:
    """Held work that changes paths a plan or an issue changes: who holds it, until when, and the paths shared."""

    number: int
    kind: OverlapKind
    title: str
    holder: str
    expires_ts: dt.datetime
    paths: list[str]


def overlaps_with_held(
    mine: list[PathIssue], skip: set[int], work: HeldWork, titles: Mapping[int, str], holder: str | None = None
) -> list[PlanOverlap]:
    """Each claimed plan and each other claimed issue whose paths meet `mine`, leaving out each number in `skip` and `holder`'s own."""
    found: list[PlanOverlap] = []
    own = {issue.number for issue in mine}
    for number, theirs in sorted(work.plans.items()):
        claim = work.claims[number]
        if number in skip or (holder is not None and claim.holder == holder):
            continue
        if paths := shared_paths(mine, [issue for issue in theirs if issue.number not in own]):
            found.append(PlanOverlap(number, 'initiative', titles.get(number, ''), claim.holder, claim.expires_ts, paths))
    for number, issue in sorted(work.issues.items()):
        claim = work.claims[number]
        if number in own or number in skip or (holder is not None and claim.holder == holder):
            continue
        if paths := shared_paths(mine, [issue]):
            found.append(PlanOverlap(number, 'issue', issue.title, claim.holder, claim.expires_ts, paths))
    return found


def initiative_titles(session: Session, numbers: Iterable[int]) -> dict[int, str]:
    numbers = list(numbers)
    if not numbers:
        return {}
    return dict(
        session.execute(select(models.Initiative.number, models.Initiative.name).where(models.Initiative.number.in_(numbers))).all()
    )


def plans_of(issues: Iterable[PathIssue]) -> dict[int, list[PathIssue]]:
    plans: dict[int, list[PathIssue]] = defaultdict(list)
    for issue in issues:
        if issue.initiative is not None:
            plans[issue.initiative].append(issue)
    return plans


def shared_paths_in_cut(session: Session, now: dt.datetime, pursuit: int | str | None) -> schemas.SharedPaths:
    """The default cut, or one pursuit's active initiatives, with each pair in it that shares a path."""
    held = live_claims_on_every_record(session, now)
    query = select(models.Initiative.number, models.Initiative.name).where(models.Initiative.status == 'active').order_by(*work_order())
    narrowed = None if pursuit is None else filtered_pursuit(session, pursuit)
    if narrowed is not None:
        query = query.where(in_pursuit(session, Kind.INITIATIVE, narrowed.number))
    active = session.execute(query).all()
    unclaimed = [row for row in active if row.number not in held]
    cut = [row for row in active if row.number in held] + (unclaimed if narrowed is not None else unclaimed[:NEXT_IN_ORDER])
    plans = plans_of(open_issues_naming_paths(session))
    in_cut = {number: plans.get(number, []) for number, _ in cut}
    return schemas.SharedPaths(
        pursuit=None if narrowed is None else schemas.PursuitSummary(number=narrowed.number, name=narrowed.name),
        next_in_order=None if narrowed is not None else NEXT_IN_ORDER,
        plans=[
            schemas.SharedPathsPlan(
                number=number,
                name=name,
                holder=None if number not in held else held[number].holder,
                issues_naming_paths=len(in_cut[number]),
                paths=sum(len(paths) for paths in paths_by_repo(in_cut[number]).values()),
            )
            for number, name in cut
        ],
        pairs=[schemas.SharedPathsPair(initiatives=(a, b), paths=paths) for a, b, paths in plan_pairs(in_cut, in_cut)],
    )


def plan_pairs(plans: Mapping[int, list[PathIssue]], asking: Iterable[int]) -> list[tuple[int, int, list[str]]]:
    """Each pair of plans, one of them in `asking`, with the paths they share. Each pair once, the lower number first."""
    pairs: dict[tuple[int, int], list[str]] = {}
    for number in asking:
        mine = plans.get(number, [])
        if not mine:
            continue
        for other, theirs in plans.items():
            pair = (min(number, other), max(number, other))
            if other == number or pair in pairs:
                continue
            if paths := shared_paths(mine, theirs):
                pairs[pair] = paths
    return [(a, b, paths) for (a, b), paths in sorted(pairs.items())]
