"""Which issues a live claim on an initiative holds, which is its plan, and which claim holds a record.

The queue, the due order, `POST /claims/next`, a hold's warnings and the upkeep holds each read
this, so they agree on one issue.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping

from sqlalchemy import ColumnElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.models.issue import DECISION
from slate.models.worklog import BUILD
from slate.schemas.queue import DECIDE
from slate.schemas.queue import Step
from slate.services.claim_views import live_claims_on_every_record
from slate.services.record_work import initiative_work
from slate.services.record_work import read_work_graph


def issue_step(issue_type: str) -> Step:
    """A decision issue waits on a person at `decide`, and every other type is built."""
    return DECIDE if issue_type == DECISION else BUILD


def issues_at_step(step: Step | None) -> ColumnElement[bool] | None:
    """The issues `issue_step` puts at `step`, as a where-clause. Any other step, or none, narrows no issue by its type."""
    if step == DECIDE:
        return models.Issue.type == DECISION
    if step == BUILD:
        return models.Issue.type != DECISION
    return None


def plan_claims(session: Session, held: Mapping[int, models.Claim]) -> dict[int, list[models.Claim]]:
    """Each issue in the plan of an initiative under a live claim, with every such claim, earliest first.

    Its queries stay the same however many initiatives are held, because a board polls it.
    """
    initiatives = dict(
        session.execute(select(models.Initiative.number, models.Initiative.id).where(models.Initiative.number.in_(list(held)))).all()
    )
    if not initiatives:
        return {}
    graph = read_work_graph(session)
    plans: dict[int, list[models.Claim]] = {}
    for claim in sorted((held[number] for number in initiatives), key=lambda claim: claim.started_ts):
        for number in initiative_work(graph, claim.record_number, initiatives[claim.record_number]).unblocks:
            plans.setdefault(number, []).append(claim)
    return plans


def held_plans(session: Session, held: Mapping[int, models.Claim]) -> dict[int, models.Claim]:
    """Each issue in the plan of an initiative under a live claim, with that claim. The earlier claim keeps an issue two plans share."""
    return {number: claims[0] for number, claims in plan_claims(session, held).items()}


def holding_claim(
    number: int, step: str | None, held: Mapping[int, models.Claim], plans: Mapping[int, models.Claim]
) -> models.Claim | None:
    """The live claim holding a record: its own, else the claimed initiative's whose plan holds it at `build`.

    A decision waits on a person whoever coordinates, so a plan never holds one. `step` is the step
    the record's queue row asks for, or None where it has none.
    """
    claim = held.get(number)
    if claim is None and step == BUILD:
        claim = plans.get(number)
    return claim


def holding_claims(session: Session, now: dt.datetime) -> dict[int, models.Claim]:
    """Every record that a live claim holds, with the claim, as `holding_claim` answers for each."""
    held = live_claims_on_every_record(session, now)
    plans = held_plans(session, held)
    types = dict(session.execute(select(models.Issue.number, models.Issue.type).where(models.Issue.number.in_(list(plans)))).all())
    holding = dict(held)
    for number in plans:
        if number not in holding and (claim := holding_claim(number, issue_step(types[number]), held, plans)) is not None:
            holding[number] = claim
    return holding
