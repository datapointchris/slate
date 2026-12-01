"""When each initiative was last touched, which the initiative board and the focus standing both read."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.orm import Session

from slate import models


def last_claimed(session: Session, initiatives: Sequence[models.Initiative]) -> dict[int, dt.datetime]:
    """When a claim last started on each initiative or on one of its issues, by the initiative's number. Ended claims count."""
    ids = [initiative.id for initiative in initiatives]
    on_issues = (
        select(models.Initiative.number.label('initiative'), models.Claim.started_ts)
        .join(models.Issue, models.Issue.initiative_id == models.Initiative.id)
        .join(models.Claim, models.Claim.record_number == models.Issue.number)
        .where(models.Initiative.id.in_(ids))
    )
    on_initiatives = (
        select(models.Initiative.number.label('initiative'), models.Claim.started_ts)
        .join(models.Claim, models.Claim.record_number == models.Initiative.number)
        .where(models.Initiative.id.in_(ids))
    )
    claims = union_all(on_issues, on_initiatives).subquery()
    rows = session.execute(select(claims.c.initiative, func.max(claims.c.started_ts)).group_by(claims.c.initiative))
    return {number: started for number, started in rows}


def last_touched(session: Session, initiatives: Sequence[models.Initiative]) -> dict[int, dt.datetime]:
    """When each initiative was last touched, by its number.

    A touch is its creation, its promotion from an idea, a claim starting on it or one of its
    issues, or one of its issues closing. A promotion keeps the idea's `created_ts`, so the
    promotion is the touch that says when it became an initiative. Every read of a touch asks
    this, so the board and the focus agree on one.
    """
    claimed = last_claimed(session, initiatives)
    promoted = dict(
        session.execute(
            select(models.Record.number, models.Record.promoted_ts).where(
                models.Record.number.in_([initiative.number for initiative in initiatives]), models.Record.promoted_ts.is_not(None)
            )
        ).all()
    )
    closed = dict(
        session.execute(
            select(models.Initiative.number, func.max(models.Issue.closed_ts))
            .join(models.Issue, models.Issue.initiative_id == models.Initiative.id)
            .where(models.Initiative.id.in_([initiative.id for initiative in initiatives]))
            .group_by(models.Initiative.number)
        ).all()
    )
    touched = {}
    for initiative in initiatives:
        moments = (initiative.created_ts, promoted.get(initiative.number), closed.get(initiative.number), claimed.get(initiative.number))
        touched[initiative.number] = max(moment for moment in moments if moment is not None)
    return touched
