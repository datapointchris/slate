"""Pursuits: finite conditions the work brings about, each read by its measure, and the roadmap ordering each one's work.

`docs/records.md` says why a pursuit holds no work, and why its roadmap lives on its memberships.
"""

from typing import Annotated

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import status
from sqlalchemy import select

from slate import models
from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.field_selection import PURSUIT
from slate.api.field_selection import Fields
from slate.api.field_selection import selects_resource_fields
from slate.api.read_declarations import SELDOM_UNCHANGED
from slate.api.read_declarations import answers_untagged
from slate.api.read_declarations import versioned
from slate.api.request_zone import RequestZone
from slate.api.resource_answers import ChangesQuery
from slate.api.resource_answers import Shape
from slate.api.resource_answers import serves_resource
from slate.schemas.resource import PursuitResource
from slate.schemas.resource import PursuitResourceList
from slate.schemas.resource import PursuitResourceWritten
from slate.services.pursuit_roadmaps import roadmap_of
from slate.services.pursuit_roadmaps import set_roadmap
from slate.services.pursuits import edit_pursuit
from slate.services.pursuits import new_pursuit
from slate.services.pursuits import pursuit_detail
from slate.services.pursuits import pursuit_view
from slate.services.pursuits import pursuit_views
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.record_lifecycle import PURSUIT_LIFECYCLE
from slate.services.record_lookup import number_asked
from slate.services.record_lookup import resolve_pursuit
from slate.services.resources import record_of
from slate.services.resources import record_resource
from slate.services.row_limit import RowLimit
from slate.services.row_limit import apply_row_limit
from slate.services.write_effects import Effects
from slate.tracing.named_work import name_record

logger = structlog.get_logger()


router = APIRouter()


def path_pursuit(ref: str, session: DbSession) -> models.Pursuit:
    """Resolve the `{ref}` segment: a number, a UUID or an exact name. A name may hold a slash, which the client escapes."""
    pursuit = resolve_pursuit(session, ref)
    name_record(pursuit.number)
    return pursuit


PursuitFromPath = Annotated[models.Pursuit, Depends(path_pursuit)]


@router.get('', response_model=list[schemas.Pursuit], status_code=status.HTTP_200_OK)
@serves_resource(PursuitResourceList)
@selects_resource_fields(PURSUIT, always=EVERY_DERIVATION)
@versioned()
def read_many(
    session: DbSession,
    shape: Shape,
    selection: Fields,
    pursuit_status: Annotated[
        str, Query(alias='status', description="A pursuit status, or 'all'. The default reads the active ones.")
    ] = 'active',
    limit: RowLimit = None,
):
    """The pursuits at `status`, in `listing_order`, each with the ideas and initiatives in it."""
    query = select(models.Pursuit).order_by(*PURSUIT_LIFECYCLE.listing_order(models.Pursuit.number.asc()))
    query = PURSUIT_LIFECYCLE.narrowed_to_status(query, pursuit_status, session)
    return shape.answer(pursuit_views(session, session.scalars(apply_row_limit(query, limit)).all()))


@router.post('', response_model=schemas.PursuitWritten, status_code=status.HTTP_201_CREATED)
@serves_resource(PursuitResourceWritten)
def create(pursuit: schemas.PursuitCreate, session: DbSession, effects: Effects, shape: Shape):
    db_obj = new_pursuit(session, pursuit)
    name_record(db_obj.number)
    session.commit()
    session.refresh(db_obj)
    logger.info('pursuit_created', number=db_obj.number, pursuit=db_obj.name)
    return shape.answer(effects.answer(schemas.PursuitWritten, pursuit=pursuit_view(session, db_obj)))


# Ahead of `read_one`, whose `{ref:path}` would otherwise read this path as a name. `refuse_routed_name` keeps it from being one.
@router.get('/{ref:path}/roadmap', response_model=schemas.PursuitRoadmap, status_code=status.HTTP_200_OK)
@versioned()
def read_roadmap(pursuit: PursuitFromPath, session: DbSession):
    """The pursuit's roadmap alone, each phase in order with each record in it, and the version a set names to replace it."""
    return roadmap_of(session, pursuit)


@router.put('/{ref:path}/roadmap', response_model=schemas.PursuitWritten, status_code=status.HTTP_200_OK)
@serves_resource(PursuitResourceWritten)
def write_roadmap(
    pursuit: PursuitFromPath,
    request: schemas.PursuitRoadmapWrite,
    session: DbSession,
    caller: CurrentCaller,
    effects: Effects,
    shape: Shape,
):
    """Apply the roadmap whole in one transaction, in place of the one at `version`, and move the version on.

    A stale `version` answers 409, and so does a record that another pursuit's roadmap holds,
    naming that pursuit. An issue in an initiative answers 422 naming the initiative. A completed
    or dropped pursuit refuses a new entry with 409, as it refuses a new member. Each issue and
    initiative newly in the roadmap is marked to be checked next.
    """
    set_roadmap(session, pursuit, request, caller_actor(caller), effects)
    session.commit()
    session.refresh(pursuit)
    logger.info('pursuit_roadmap_set', number=pursuit.number, version=pursuit.roadmap_version, phases=len(request.phases))
    return shape.answer(effects.answer(schemas.PursuitWritten, pursuit=pursuit_view(session, pursuit)))


@router.get('/{ref:path}', response_model=schemas.PursuitDetail, status_code=status.HTTP_200_OK)
@serves_resource(PursuitResource)
@selects_resource_fields(PURSUIT)
@answers_untagged(because=SELDOM_UNCHANGED)
def read_one(
    ref: str,
    pursuit: PursuitFromPath,
    session: DbSession,
    zone: RequestZone,
    shape: Shape,
    selection: Fields,
    changes: ChangesQuery = None,
):
    """Under the resource media type, the pursuit whole, as `GET /records/{number}` answers it, or the fields that `fields` names."""
    if shape.asked:
        return shape.resource(
            record_resource(
                session,
                record_of(session, pursuit.number),
                zone,
                changes,
                selection.needs,
                asked_as=number_asked(session, ref, pursuit.number),
            )
        )
    return pursuit_detail(session, pursuit)


@router.patch('/{ref:path}', response_model=schemas.PursuitWritten, status_code=status.HTTP_200_OK)
@serves_resource(PursuitResourceWritten)
def update(pursuit: PursuitFromPath, update: schemas.PursuitUpdate, session: DbSession, effects: Effects, shape: Shape):
    """Rename, describe, measure, name the big idea it serves, complete, drop with a reason, shelve or reopen it.

    Every record in it stays in it, and its roadmap stays as it is.
    """
    edit_pursuit(session, pursuit, update)
    session.commit()
    session.refresh(pursuit)
    return shape.answer(effects.answer(schemas.PursuitWritten, pursuit=pursuit_view(session, pursuit)))
