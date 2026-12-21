from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from uuid import UUID
from uuid import uuid7

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import SmallInteger
from sqlalchemy import Text
from sqlalchemy import Uuid
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from slate.database.base import Base
from slate.models.record import Kind
from slate.models.record import NumberedRecord
from slate.models.record import record_link
from slate.models.record_lifecycle import ACTIVE
from slate.models.record_lifecycle import DROPPED
from slate.models.record_lifecycle import LIFECYCLE_STATUSES
from slate.models.record_lifecycle import TERMINAL_LIFECYCLE_STATUSES

if TYPE_CHECKING:
    from slate.models.issue import Issue
    from slate.models.worklog import StepName

# `someday` holds ideas not yet taken on: its issues wait until the initiative is
# active, except one that work outside someday depends on, and it holds no slot in the queue.
INITIATIVE_STATUSES = LIFECYCLE_STATUSES
TERMINAL_INITIATIVE_STATUSES = TERMINAL_LIFECYCLE_STATUSES

# The steps every initiative runs, each with why it cannot be marked as one it will not run. It is
# declared here rather than beside `StepName`, because the worklog's models import this module.
ALWAYS_PLANNED_STEPS: dict[StepName, str] = {
    'preflight': 'work large enough to be an initiative needs one',
    'build': "an initiative's issues are its build",
}
ALWAYS_PLANNED_SQL = ', '.join(f"'{step}'" for step in sorted(ALWAYS_PLANNED_STEPS))


class InitiativeStatus(Base):
    __tablename__ = 'initiative_statuses'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class Initiative(NumberedRecord, Base):
    """A bounded outcome that groups issues, and the slot they share in the queue.

    An initiative has a definition of done. Work with no end is a label instead,
    because an initiative that can never finish holds its issues' place in the
    queue forever. Only an active initiative keeps its issues together in the
    queue, so closing one releases the issues still open inside it.
    """

    RECORD_KIND = Kind.INITIATIVE
    # Its name is its title.
    CHECKED_TEXT = {'name': 'slate.title', 'summary': 'slate.summary'}

    __tablename__ = 'initiatives'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    # Unique among ACTIVE initiatives only, so a finished initiative's name can be reused.
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # What is true when the work is done, in one line. The request schema holds its shape.
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, ForeignKey('initiative_statuses.name'), nullable=False, server_default='active')
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A tier on the scale PRIORITY_TIERS in record.py names. Nothing orders by it and no read serves it.
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default='0')
    # False keeps every issue in it from an unattended fix, so a step of one
    # design is never landed alone. An initiative starts false and is opened to
    # one by setting it true.
    autofix: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text('false'))
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    closed_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    issues: Mapped[list[Issue]] = relationship('Issue', back_populates='initiative')

    __table_args__ = (
        *record_link(RECORD_KIND),
        CheckConstraint(f"status <> '{DROPPED}' OR status_reason IS NOT NULL", name='initiative_dropped_requires_reason'),
        CheckConstraint('priority BETWEEN 0 AND 4', name='initiative_priority_range'),
        Index('uq_initiatives_name_active', 'name', unique=True, postgresql_where=text(f"status = '{ACTIVE}'")),
    )

    def __repr__(self):
        return f'Initiative(id={self.id!r}, name={self.name!r}, status={self.status!r})'


class InitiativeStepNotPlanned(Base):
    """A step of its life the initiative will not run, so the queue never offers it. A step with no row is planned.

    A step in `ALWAYS_PLANNED_STEPS` is never one, for the reason it gives.
    """

    __tablename__ = 'initiative_steps_not_planned'
    initiative_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('initiatives.id', ondelete='CASCADE'), primary_key=True)
    step: Mapped[str] = mapped_column(Text, ForeignKey('worklog_steps.name'), primary_key=True)
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))

    __table_args__ = (CheckConstraint(f'step NOT IN ({ALWAYS_PLANNED_SQL})', name='never_build_or_preflight'),)

    def __repr__(self) -> str:
        return f'InitiativeStepNotPlanned(initiative_id={self.initiative_id!r}, step={self.step!r})'


class InitiativeDependency(Base):
    """`initiative_id`'s open issues are blocked while the record `depends_on_number` names is open.

    The waited-on end is a record number, because it may be an initiative or an issue. The API
    refuses an idea. `services/open_records.is_open` decides when either end is open, and a someday
    initiative counts as open.
    """

    __tablename__ = 'initiative_dependencies'
    initiative_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('initiatives.id', ondelete='CASCADE'), primary_key=True)
    depends_on_number: Mapped[int] = mapped_column(BigInteger, ForeignKey('records.number', ondelete='CASCADE'), primary_key=True)

    __table_args__ = (Index('idx_initiative_dependencies_depends_on', 'depends_on_number'),)

    def __repr__(self):
        return f'InitiativeDependency(initiative_id={self.initiative_id!r}, depends_on_number={self.depends_on_number!r})'
