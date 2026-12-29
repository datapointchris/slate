"""Narrowings an issue list and the ready queue share."""

from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from slate import models
from slate.services.footprint import has_member
from slate.services.footprint import has_no_member
from slate.services.issue_readiness import IssueReadiness
from slate.services.record_lookup import resolve_label


def apply_repo_filter(query: Select, repo: str | None) -> Select:
    """Narrow to the issues whose footprint reaches one repo. An explicit empty string asks for the issues reaching none."""
    if repo is None:
        return query
    if repo == '':
        return query.where(has_no_member())
    return query.where(has_member(repo))


def apply_label_filter(query: Select, label: str | None, session: Session) -> Select:
    if label is None:
        return query
    label_row = resolve_label(session, label)
    return query.where(
        models.Issue.id.in_(select(models.IssueLabelAssignment.issue_id).where(models.IssueLabelAssignment.label_id == label_row.id))
    )


class AutofixColumns(Protocol):
    """What `IssueReadiness.is_autofixable` reads of an issue, which a model and a light row of its columns both carry."""

    autofix: bool
    initiative_id: UUID | None
    parent_id: UUID | None


def autofixable_filtered[Listed: AutofixColumns](issues: list[Listed], readiness: IssueReadiness, autofixable: bool | None) -> list[Listed]:
    """Autofixable is derived on every read, so it narrows rows already read rather than the query."""
    if autofixable is None:
        return issues
    return [issue for issue in issues if readiness.is_autofixable(issue.autofix, issue.initiative_id, issue.parent_id) == autofixable]
