"""Which plans change the same files, read from the paths every open issue of each one names, ready or blocked.

`issue_paths.py` says when two paths overlap. A plan is an initiative's open issues, so the issues
of a plan sitting behind its edges count as much as its ready ones. Two plans share each path that
`meeting` returns in either direction, on a repo both name, written `<repo>:<path>`. Both
directions count, because a directory on one side meets several files on the other.
`slate next`, an initiative's hold and the upkeep brief read this, so they name the same paths.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.models.record import Kind
from slate.services.held_plans import held_plans
from slate.services.issue_paths import meeting
from slate.services.open_records import is_open


@dataclass(frozen=True)
class PathIssue:
    """An open issue naming paths: its initiative's number where it has one."""

    number: int
    title: str
    initiative: int | None
    repo: str
    paths: tuple[str, ...]


def open_issues_naming_paths(session: Session) -> list[PathIssue]:
    rows = session.execute(
        select(models.Issue.number, models.Issue.title, models.Initiative.number, models.Issue.repo, models.Issue.paths)
        .outerjoin(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
        .where(is_open(Kind.ISSUE), models.Issue.repo.is_not(None), models.Issue.paths != [])
    ).all()
    return [PathIssue(number, title, initiative, repo or '', tuple(paths)) for number, title, initiative, repo, paths in rows]


def paths_by_repo(issues: Iterable[PathIssue]) -> dict[str, set[str]]:
    by_repo: dict[str, set[str]] = defaultdict(set)
    for issue in issues:
        by_repo[issue.repo].update(issue.paths)
    return by_repo


def shared_paths(mine: Iterable[PathIssue], theirs: Iterable[PathIssue]) -> list[str]:
    """Each `<repo>:<path>` that `meeting` returns in either direction between two sets of issues."""
    own, other = paths_by_repo(mine), paths_by_repo(theirs)
    shared: set[str] = set()
    for repo in own.keys() & other.keys():
        shared.update(f'{repo}:{path}' for path in meeting(own[repo], other[repo]))
        shared.update(f'{repo}:{path}' for path in meeting(other[repo], own[repo]))
    return sorted(shared)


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
    """Another record's work that changes paths a plan or an issue changes: who holds it, where held, and the paths shared."""

    number: int
    kind: OverlapKind
    title: str
    holder: str | None
    expires_ts: dt.datetime | None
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
