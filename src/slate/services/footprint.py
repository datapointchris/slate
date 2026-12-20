"""Every write to an issue's footprint, and the reads of it that SQL queries share.

A create declares its members through `Issue.footprint`. An edit replaces them here with statements
of its own: `footprint` names the whole set, and `repo` and `paths` name the one declared member. A
commit link grows the footprint in one upsert, so two links landing at once cannot lose a path.

`repo` and `paths` on an answer are the first declared member's, which `first_declared` picks in
`FOOTPRINT_ORDER`, as `Issue.footprint` loads. A query reading many issues uses
`FIRST_DECLARED_REPO` or `member_repos` rather than loading every member.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import any_
from sqlalchemy import delete
from sqlalchemy import distinct
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal_column
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.footprint_member import DECLARED
from slate.models.footprint_member import FOOTPRINT_ORDER
from slate.models.footprint_member import declared_members
from slate.models.footprint_member import first_declared
from slate.schemas.issue import normalized_path
from slate.services.estimates import note_footprint_edit
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

Member = models.FootprintMember

# The first declared member's repo, for a query over issues that loads no member.
FIRST_DECLARED_REPO = (
    select(Member.repo)
    .where(Member.issue_id == models.Issue.id, Member.joined_by == DECLARED)
    .order_by(*FOOTPRINT_ORDER)
    .limit(1)
    .correlate(models.Issue)
    .scalar_subquery()
)

# Inside ON CONFLICT DO UPDATE, `footprint_members.paths` is the row held and `excluded.paths` the link's.
ADDED_PATH_UNCOVERED = """
    NOT EXISTS (
        SELECT 1 FROM unnest(footprint_members.paths) AS held
        WHERE added = held OR starts_with(added, held || '/')
    )
"""
GROWN_PATHS: ColumnElement[list[str]] = literal_column(f"""ARRAY(
    SELECT path FROM (
        SELECT unnest(footprint_members.paths) AS path
        UNION
        SELECT added FROM unnest(excluded.paths) AS added WHERE {ADDED_PATH_UNCOVERED}
    ) AS kept ORDER BY path
)""")
ADDS_A_PATH: ColumnElement[bool] = literal_column(f'EXISTS (SELECT 1 FROM unnest(excluded.paths) AS added WHERE {ADDED_PATH_UNCOVERED})')


def has_member(repo: str) -> ColumnElement[bool]:
    """Whether an issue's footprint reaches `repo`, whoever added the member."""
    return exists().where(Member.issue_id == models.Issue.id, Member.repo == repo)


def has_no_member() -> ColumnElement[bool]:
    return ~exists().where(Member.issue_id == models.Issue.id)


def member_repos() -> Any:
    """Each repo an issue's footprint reaches, in footprint order, or null where it reaches none."""
    return (
        select(func.array_agg(aggregate_order_by(Member.repo, *FOOTPRINT_ORDER)))
        .where(Member.issue_id == models.Issue.id)
        .correlate(models.Issue)
        .scalar_subquery()
    )


def repos_of_grouped_issues(kept: ColumnElement[bool]) -> Any:
    """Every repo reached by the `kept` issues of a query grouped over issues, or null where none is.

    The `array_agg` reads only the outer query's issues, so Postgres runs it at that level, once per group.
    """
    ids = func.array_agg(models.Issue.id).filter(kept)
    return select(func.array_agg(distinct(Member.repo))).where(Member.issue_id == any_(ids)).scalar_subquery()


def members_by_number(session: Session, numbers: Collection[int]) -> dict[int, list[models.FootprintMember]]:
    """Each issue's members in footprint order, by its number, for a read that loads no issue whole."""
    if not numbers:
        return {}
    rows = session.execute(
        select(models.Issue.number, Member)
        .join(Member, Member.issue_id == models.Issue.id)
        .where(models.Issue.number.in_(list(numbers)))
        .order_by(*FOOTPRINT_ORDER)
    )
    found: dict[int, list[models.FootprintMember]] = {}
    for number, member in rows:
        found.setdefault(number, []).append(member)
    return found


def footprint_views(members: Iterable[models.FootprintMember]) -> list[schemas.FootprintMember]:
    return [schemas.FootprintMember.model_validate(member) for member in members]


def member_repos_or_none(members: Iterable[models.FootprintMember | schemas.FootprintMember]) -> list[str | None]:
    """Each member's repo, or a lone None for an issue reaching none, as a board cuts issues by repo."""
    return [member.repo for member in members] or [None]


def first_repo_and_paths(members: Iterable[models.FootprintMember]) -> tuple[str | None, list[str]]:
    first = first_declared(members)
    return (None, []) if first is None else (first.repo, list(first.paths))


def unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def ensure_paths_have_a_repo(repo: str | None, paths: list[str]) -> None:
    """A path is read in the issue's repo, so on no repo it names nothing to compare."""
    if paths and repo is None:
        raise unprocessable(f"Paths are relative to the issue's repo, and this issue is on none: {', '.join(paths)}. Give it a repo.")


def created_members(issue: schemas.IssueCreate) -> list[models.FootprintMember]:
    """The declared members of a new issue: its `footprint`, else its `repo` with its `paths`, else none."""
    if issue.footprint is not None:
        return declared_members(*((member.repo, member.paths) for member in issue.footprint))
    ensure_paths_have_a_repo(issue.repo, issue.paths)
    return [] if issue.repo is None else declared_members((issue.repo, issue.paths))


def refuse_one_member_edit(issue: models.Issue, declared: list[models.FootprintMember]) -> None:
    repos = [member.repo for member in declared]
    flags = ' '.join(f'--repo {repo}' for repo in repos)
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            f'#{issue.number} declares {len(repos)} repos ({", ".join(repos)}), so repo and paths name no one of them. '
            f'Send footprint with every repo and its paths, as `slate issues edit {issue.number} {flags} --path <repo>:<path>` does.'
        ),
    )


@dataclass(frozen=True)
class FootprintEdit:
    """The declared members an update leaves, by repo, in order. `replaces_every_member` removes every other member, whoever added it."""

    wanted: dict[str, list[str]]
    replaces_every_member: bool


def footprint_edit(issue: models.Issue, update: schemas.IssueUpdate, update_data: dict[str, Any]) -> FootprintEdit | None:
    """The footprint an update asks for, taking `footprint`, `repo` and `paths` out of its data, or None where it names none.

    `footprint` names every member, read from the validated update so a member sent with no paths
    has none. `repo` and `paths` replace the one declared member, so an issue declaring two or more
    refuses them, and a member that a commit link added stays.
    """
    if 'footprint' in update_data:
        del update_data['footprint']
        return FootprintEdit({member.repo: member.paths for member in update.footprint or []}, replaces_every_member=True)
    if 'repo' not in update_data and 'paths' not in update_data:
        return None
    declared = [member for member in issue.footprint if member.is_declared]
    if len(declared) > 1:
        refuse_one_member_edit(issue, declared)
    held = declared[0] if declared else None
    repo = update_data.pop('repo') if 'repo' in update_data else (held.repo if held else None)
    paths = update_data.pop('paths') if 'paths' in update_data else (list(held.paths) if held else [])
    ensure_paths_have_a_repo(repo, paths)
    return FootprintEdit({} if repo is None else {repo: paths}, replaces_every_member=False)


def replace_declared(session: Session, issue: models.Issue, edit: FootprintEdit, now: dt.datetime) -> tuple[bool, list[str]]:
    """Declare each member the edit wants, in its order, and remove each member it drops.

    Answers whether any row changed, and each repo removed. The upsert runs before the delete, so
    the first declared member moves once and `issues.repo` moves with it once.
    """
    changed = False
    if edit.wanted:
        statement = insert(Member).values(
            [
                {'issue_id': issue.id, 'repo': repo, 'paths': paths, 'joined_by': DECLARED, 'joined_ts': now, 'position': position}
                for position, (repo, paths) in enumerate(edit.wanted.items())
            ]
        )
        upserted = statement.on_conflict_do_update(
            index_elements=[Member.issue_id, Member.repo],
            set_={'paths': statement.excluded.paths, 'joined_by': DECLARED, 'position': statement.excluded.position},
            where=or_(
                Member.paths.is_distinct_from(statement.excluded.paths),
                Member.joined_by != DECLARED,
                Member.position != statement.excluded.position,
            ),
        )
        changed = bool(session.execute(upserted.returning(Member.repo)).all())
    dropped = delete(Member).where(Member.issue_id == issue.id, Member.repo.not_in(list(edit.wanted)))
    if not edit.replaces_every_member:
        dropped = dropped.where(Member.joined_by == DECLARED)
    removed = list(session.execute(dropped.returning(Member.repo)).scalars())
    session.expire(issue, ['footprint'])
    return changed or bool(removed), removed


def apply_footprint_edit(session: Session, issue: models.Issue, edit: FootprintEdit, now: dt.datetime, effects: WriteEffects) -> None:
    """Write the edit, naming each repo it removes, so an open issue whose members changed writes a later estimate."""
    changed, removed = replace_declared(session, issue, edit, now)
    for repo in removed:
        effects.did(WriteEffectCode.FOOTPRINT_MEMBER_LEFT, f"{repo} left #{issue.number}'s footprint", issue.number)
    if changed:
        note_footprint_edit(session, issue)


def split_paths(paths: Iterable[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """The paths that `normalized_path` reads, less any another one covers, and each refused path with the reason."""
    kept: set[str] = set()
    refused: list[tuple[str, str]] = []
    for raw in paths:
        try:
            kept.add(normalized_path(raw))
        except ValueError as error:
            refused.append((raw, str(error)))
    return sorted(path for path in kept if not any(path.startswith(other + '/') for other in kept)), refused


def grow_footprint(
    session: Session, issue: models.Issue, repo: str, paths: list[str], sha: str, now: dt.datetime, effects: WriteEffects
) -> None:
    """Add the commit's repo to the issue's footprint, joined by its sha, or add to that member the paths none of its own covers.

    A new member goes after the last. A path the grammar refuses is left out and named. A commit
    adding no path to a member, as a merge does, changes nothing. The growth writes no later
    estimate, so a build's own commits never move its estimate mid-build.
    """
    kept, refused = split_paths(paths)
    for raw, reason in refused:
        effects.warn(WriteEffectCode.PATH_REFUSED, f"Left {raw!r} out of #{issue.number}'s footprint: {reason}", issue.number)
    after_the_last = select(func.coalesce(func.max(Member.position) + 1, 0)).where(Member.issue_id == issue.id).scalar_subquery()
    statement = insert(Member).values(issue_id=issue.id, repo=repo, paths=kept, joined_by=sha, joined_ts=now, position=after_the_last)
    upserted = statement.on_conflict_do_update(
        index_elements=[Member.issue_id, Member.repo], set_={'paths': GROWN_PATHS}, where=ADDS_A_PATH
    )
    grown = session.execute(upserted.returning(Member.paths, Member.joined_ts)).first()
    session.expire(issue, ['footprint'])
    if grown is None:
        return
    if grown.joined_ts == now:
        message = f"{repo} joined #{issue.number}'s footprint by commit {sha}"
    else:
        message = f"#{issue.number}'s footprint in {repo} now names {', '.join(grown.paths)}"
    effects.did(WriteEffectCode.FOOTPRINT_GREW, message, issue.number)
