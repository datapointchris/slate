"""One line for each record of any kind, read from its kind's table by number. An idea has no status."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import Select
from sqlalchemy import null
from sqlalchemy import select
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.record import Kind

# Each kind's columns that a summary reads: its title or name, then its status where it has one.
# `services/changed_since.py` reads the same columns to tell which writes change a summary.
SUMMARY_COLUMNS: dict[Kind, tuple[InstrumentedAttribute[str], InstrumentedAttribute[str] | None]] = {
    Kind.ISSUE: (models.Issue.title, models.Issue.status),
    Kind.INITIATIVE: (models.Initiative.name, models.Initiative.status),
    Kind.IDEA: (models.Idea.title, None),
    Kind.PURSUIT: (models.Pursuit.name, models.Pursuit.status),
}


def summary_query(kind: Kind, numbers: list[int]) -> Select[int, str, str | None]:
    """Each numbered record of `kind` as its number, its title or name, and its status."""
    model = models.KIND_MODELS[kind]
    title, status = SUMMARY_COLUMNS[kind]
    return select(model.number, title, null() if status is None else status).where(model.number.in_(numbers))


def record_summaries(session: Session, numbers: Iterable[int]) -> dict[int, schemas.RecordSummary]:
    wanted = sorted(set(numbers))
    if not wanted:
        return {}
    return {
        number: schemas.RecordSummary(number=number, kind=kind, title=title, status=status)
        for kind in Kind
        for number, title, status in session.execute(summary_query(kind, wanted)).all()
    }
