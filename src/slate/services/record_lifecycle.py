"""The checks and the list order every kind on `LIFECYCLE_STATUSES` shares: initiatives and pursuits."""

from __future__ import annotations

import dataclasses as dc
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import case
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.models.record_lifecycle import ACTIVE
from slate.models.record_lifecycle import DROPPED
from slate.models.record_lifecycle import LIFECYCLE_STATUSES
from slate.services.vocabulary import validate_lookup

# The status a list read takes to answer every status.
ALL_STATUSES = 'all'


@dc.dataclass(frozen=True)
class Lifecycle[Model: models.Initiative | models.Pursuit]:
    """One kind on the lifecycle: its table, the lookup table naming its statuses, and its noun with and without an article."""

    model: type[Model]
    statuses: type[models.InitiativeStatus] | type[models.PursuitStatus]
    noun: str
    one: str

    def validate_status(self, value: str, session: Session) -> None:
        validate_lookup(session, self.statuses, value, f'{self.noun} status')

    def require_reason_when_dropped(self, value: str, reason: str | None) -> None:
        """A dropped record says why, so nobody takes it up again without reading the reason."""
        if value == DROPPED and not reason:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f'Dropping {self.one} requires a reason. Say why it is dropped.',
            )

    def ensure_active_name_available(self, session: Session, name: str, exclude_id: UUID | None = None) -> None:
        """Only an active record holds its name, so a finished one never blocks starting a new one."""
        query = select(self.model).where(self.model.name == name, self.model.status == ACTIVE)
        if exclude_id is not None:
            query = query.where(self.model.id != exclude_id)
        if (existing := session.scalars(query).first()) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'An active {self.noun} named {name!r} already exists (#{existing.number}).',
            )

    def ensure_edit_name_available(self, session: Session, record: Model, value: str, name: str) -> None:
        """Refuse an edit leaving `record` active under a name another active record holds.

        A record already active under its name took that name when it became active, so the check
        runs only where the edit renames it or makes it active.
        """
        if value == ACTIVE and (name != record.name or record.status != ACTIVE):
            self.ensure_active_name_available(session, name, exclude_id=record.id)

    def listing_order(self, *within_status: ColumnElement[Any]) -> tuple[ColumnElement[Any], ...]:
        """The statuses in `LIFECYCLE_STATUSES`' order, finished records latest first, and the rest as `within_status` says."""
        position = case({value: at for at, value in enumerate(LIFECYCLE_STATUSES)}, value=self.model.status)
        return position.asc(), self.model.closed_ts.desc().nullsfirst(), *within_status

    def narrowed_to_status(self, query: Select, value: str, session: Session) -> Select:
        """Narrow to one status, refusing one that does not exist. `ALL_STATUSES` leaves every one."""
        if value == ALL_STATUSES:
            return query
        validate_lookup(session, self.statuses, value, f'{self.noun} status', extra=(ALL_STATUSES,))
        return query.where(self.model.status == value)


INITIATIVE_LIFECYCLE = Lifecycle(models.Initiative, models.InitiativeStatus, 'initiative', 'an initiative')
PURSUIT_LIFECYCLE = Lifecycle(models.Pursuit, models.PursuitStatus, 'pursuit', 'a pursuit')
