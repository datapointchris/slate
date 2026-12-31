"""Each idea's judged size: how many issues its work would take once planned, one per session's change.

An upkeep pass judges it from the description, as it judges benefit. `services/estimates.py` then
draws the idea's estimate from completed work of that size, rather than from the few records ever
promoted from an idea. The judgment keeps a hash of the description it read. So an edited
description lists the idea for a new judgment, while the old one keeps pricing it meanwhile.
"""

from __future__ import annotations

import hashlib
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas

type SizeDue = Literal['unsized', 'description_changed']


def description_hash(description: str | None) -> str:
    return hashlib.sha256((description or '').encode()).hexdigest()


def set_size(idea: models.Idea, judgment: schemas.IdeaSizeJudgment) -> None:
    """Set the idea's size and its reason, against the description it reads now."""
    idea.size_issues, idea.size_reason = judgment.issues, judgment.reason
    idea.sized_description_hash = description_hash(idea.description)


def size_view(idea: models.Idea) -> schemas.IdeaSize | None:
    if idea.size_issues is None or idea.size_reason is None:
        return None
    current = idea.sized_description_hash == description_hash(idea.description)
    return schemas.IdeaSize(issues=idea.size_issues, reason=idea.size_reason, current=current)


def ideas_due_a_size(session: Session) -> dict[int, SizeDue]:
    """Each open idea never sized, or whose description changed after its size was judged, by its number."""
    rows = session.execute(select(models.Idea.number, models.Idea.description, models.Idea.size_issues, models.Idea.sized_description_hash))
    due: dict[int, SizeDue] = {}
    for number, description, issues, judged_hash in rows:
        if issues is None:
            due[number] = 'unsized'
        elif judged_hash != description_hash(description):
            due[number] = 'description_changed'
    return due
