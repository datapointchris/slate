"""Pursuits: finite conditions the work brings about, each toward one of the vision's big ideas, and the records serving each.

A pursuit is read from what is measured rather than from time spent, and `measure` names the
command that reads where it stands. It completes once that measure holds, or it is dropped, which
sets it apart from a tag, a category with no end. `serves` names the big idea by its key in the
fleet vision's table. It holds no work and no slot, so the queue never lists one and a claim never
holds one. Ideas, initiatives and issues in no initiative join pursuits many to many through
`record_pursuits`, which hangs off `records` by the member's number and off `pursuits` by its id.
An issue in an initiative reads its initiative's pursuits, derived on every read.

A pursuit's roadmap orders some of its members in phases. A roadmap entry is a membership with a
`roadmap_phase`, keyed onto `pursuit_phases`, so every refusal of a membership covers the entry. A
record sits in at most one roadmap, through a partial unique index, while it may join several
pursuits. `roadmap_version` counts each change to the roadmap, so a whole write naming the version
it read is refused once another write moved it.
"""

from __future__ import annotations

import datetime as dt
from uuid import UUID
from uuid import uuid7

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import ForeignKeyConstraint
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import Uuid
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record import Kind
from slate.models.record import NumberedRecord
from slate.models.record import record_link
from slate.models.record_change import KNOWN_BY
from slate.models.record_lifecycle import ACTIVE
from slate.models.record_lifecycle import DROPPED
from slate.models.record_lifecycle import LIFECYCLE_STATUSES
from slate.models.record_lifecycle import TERMINAL_LIFECYCLE_STATUSES

PURSUIT_STATUSES = LIFECYCLE_STATUSES
TERMINAL_PURSUIT_STATUSES = TERMINAL_LIFECYCLE_STATUSES


class PursuitStatus(Base):
    __tablename__ = 'pursuit_statuses'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class Pursuit(NumberedRecord, Base):
    """One finite condition the work brings about, the big idea it serves, and the command that reads where it stands."""

    RECORD_KIND = Kind.PURSUIT
    CHECKED_TEXT = {'name': 'slate.title', 'summary': 'slate.summary'}

    __tablename__ = 'pursuits'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    # Unique among active pursuits only, so a finished pursuit's name can be reused.
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # What the condition means, in one line.
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The command that reads where the pursuit stands, on one line. Null where nothing measures it yet.
    measure: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The key of the big idea it serves, from the fleet vision's table. slate checks no key against it.
    serves: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How many times its roadmap changed, which a roadmap set names to say what it read.
    roadmap_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    status: Mapped[str] = mapped_column(Text, ForeignKey('pursuit_statuses.name'), nullable=False, server_default='active')
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    closed_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        *record_link(RECORD_KIND),
        CheckConstraint(f"status <> '{DROPPED}' OR status_reason IS NOT NULL", name='pursuit_dropped_requires_reason'),
        Index('uq_pursuits_name_active', 'name', unique=True, postgresql_where=text(f"status = '{ACTIVE}'")),
        {'info': {KNOWN_BY: 'name'}},
    )

    def __repr__(self) -> str:
        return f'Pursuit(number={self.number!r}, name={self.name!r}, status={self.status!r})'


class PursuitPhase(Base):
    """One phase of a pursuit's roadmap, and the condition that ends it, in words.

    `position` runs 1, 2, … in the order the phases run. A phase closes once every record in it
    closes, and the current phase is the lowest one holding an open record.
    """

    __tablename__ = 'pursuit_phases'
    pursuit_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('pursuits.id', ondelete='CASCADE'), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    ends_when: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (CheckConstraint('position >= 1', name='phase_position_from_one'),)

    def __repr__(self) -> str:
        return f'PursuitPhase(pursuit_id={self.pursuit_id!r}, position={self.position!r})'


class RecordPursuit(Base):
    """An idea, an initiative or an issue in no initiative, in a pursuit. The API refuses any other member.

    `roadmap_phase` is the phase of the pursuit's roadmap the record sits in, and null for a member
    outside the roadmap.
    """

    __tablename__ = 'record_pursuits'
    record_number: Mapped[int] = mapped_column(BigInteger, ForeignKey('records.number', ondelete='CASCADE'), primary_key=True)
    pursuit_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('pursuits.id', ondelete='CASCADE'), primary_key=True)
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    roadmap_phase: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ['pursuit_id', 'roadmap_phase'],
            ['pursuit_phases.pursuit_id', 'pursuit_phases.position'],
            name='fk_record_pursuits_roadmap_phase_pursuit_phases',
        ),
        Index('idx_record_pursuits_pursuit', 'pursuit_id'),
        Index('uq_record_pursuits_one_roadmap', 'record_number', unique=True, postgresql_where=text('roadmap_phase IS NOT NULL')),
    )

    def __repr__(self) -> str:
        return f'RecordPursuit(record_number={self.record_number!r}, pursuit_id={self.pursuit_id!r}, roadmap_phase={self.roadmap_phase!r})'
