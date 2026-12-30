"""Create initiatives, and the checks every create and edit of one makes."""

import datetime as dt
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import case
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.initiative import TERMINAL_INITIATIVE_STATUSES
from slate.models.record_lifecycle import ACTIVE
from slate.services.idea_promotion import PromotedIdea
from slate.services.idea_promotion import in_place_of
from slate.services.issue_readiness import PINNED
from slate.services.issue_readiness import UNPINNED
from slate.services.record_lifecycle import INITIATIVE_LIFECYCLE
from slate.services.record_lookup import record_number
from slate.services.record_pursuits import resolve_pursuits
from slate.services.record_pursuits import set_record_pursuits
from slate.services.record_tags import resolve_tags
from slate.services.record_tags import set_record_tags
from slate.services.steps_not_planned import set_steps_not_planned
from slate.services.write_effects import WriteEffects


def refuse_number_shaped_name(name: str) -> None:
    """A name that reads as `N` or `#N` would resolve to the initiative holding that number."""
    if (number := record_number(name)) is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f'{name!r} reads as the number {number}, so it cannot name an initiative. Name it in words.',
        )


def work_order() -> tuple[ColumnElement[Any], ...]:
    """The order the queue takes initiatives in: pinned first, then the highest placed score, unscored last and oldest first."""
    pin = case((models.Initiative.pinned_ts.is_(None), UNPINNED), else_=PINNED)
    return pin.asc(), models.Initiative.placed_score.desc().nulls_last(), models.Initiative.number.asc()


def listed_initiatives(query: Select, initiative_status: str, session: Session) -> Select:
    """`query` over initiatives, narrowed to a status and in the order to list them."""
    narrowed = INITIATIVE_LIFECYCLE.narrowed_to_status(query, initiative_status, session)
    return narrowed.order_by(*INITIATIVE_LIFECYCLE.listing_order(*work_order()))


# Each is a literal path under /initiatives, which routing reaches before an initiative named for it.
ROUTED_NAMES = frozenset({'progress', 'board', 'board/text'})
# Each ends a route under /initiatives/{id} whose method the bare /initiatives/{id} also answers, so a
# name ending in one reaches that route: GET .../steps rather than the read, DELETE .../pin rather than the delete.
ROUTED_SUFFIXES = ('/steps', '/scenarios', '/pin')


def refuse_routed_name(name: str) -> None:
    """A name a route under /initiatives takes could never be read back by name."""
    if name in ROUTED_NAMES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f'{name!r} is the path GET /initiatives/{name} reads, so it cannot name an initiative. Name it in other words.',
        )
    if suffix := next((suffix for suffix in ROUTED_SUFFIXES if name.endswith(suffix)), None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f'{name!r} ends in {suffix!r}, which routes /initiatives/{name} to another read or write. Name it in other words.',
        )


def new_initiative(
    session: Session, initiative: schemas.InitiativeCreate, effects: WriteEffects, from_idea: PromotedIdea | None = None
) -> models.Initiative:
    """Add an initiative after every check a create makes.

    Its record goes last and takes its writer's flow, as every new one does. In place of an idea, it
    keeps the idea's record, `id` and `created_ts`, with the place, pin and flow the record holds.
    A record keeps its tags and pursuits where `initiative` names none, and a new one holds none.
    """
    refuse_number_shaped_name(initiative.name)
    refuse_routed_name(initiative.name)
    INITIATIVE_LIFECYCLE.validate_status(initiative.status, session)
    INITIATIVE_LIFECYCLE.require_reason_when_dropped(initiative.status, initiative.status_reason)
    if initiative.status == ACTIVE:
        INITIATIVE_LIFECYCLE.ensure_active_name_available(session, initiative.name)
    tags = resolve_tags(session, initiative.tags)
    pursuits = resolve_pursuits(session, initiative.pursuits)

    db_obj = models.Initiative(
        name=initiative.name,
        summary=initiative.summary,
        description=initiative.description,
        status=initiative.status,
        status_reason=initiative.status_reason,
        autofix=initiative.autofix,
        **in_place_of(from_idea),
    )
    if db_obj.status in TERMINAL_INITIATIVE_STATUSES:
        db_obj.closed_ts = dt.datetime.now(dt.UTC)
    session.add(db_obj)
    session.flush()
    if 'tags' in initiative.model_fields_set:
        set_record_tags(session, db_obj.number, tags)
    if 'pursuits' in initiative.model_fields_set:
        set_record_pursuits(session, db_obj.number, pursuits, effects)
    set_steps_not_planned(session, db_obj.id, initiative.not_planned_steps)
    return db_obj
