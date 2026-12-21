"""The planning records and the one number every kind is addressed by.

Ideas, initiatives, issues and pursuits are kinds of one record. `records` holds a row per
number, saying which kind holds it, and each kind's table references its row one to one. That is
class table inheritance. A claim, and anything else that attaches to "a record", holds one foreign key to
`records` whatever the kind.

Each kind's table carries the kind it is beside the number, and references `records` on both. So
the database refuses an issue whose number is recorded as an initiative's. A promotion changes an
idea's kind in place, the subtype change of class table inheritance: the `ideas` row goes, the
`records` row takes the new kind, and the new kind's row takes the idea's number and `id`.

`rank` is every record's place in the one order `slate next` reads, so ideas, initiatives and
issues are placed against each other in one space. `services/fractional_rank.py` moves it.
"""

from __future__ import annotations

import datetime as dt
import enum
from typing import Any
from typing import ClassVar

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Double
from sqlalchemy import FetchedValue
from sqlalchemy import ForeignKey
from sqlalchemy import ForeignKeyConstraint
from sqlalchemy import Index
from sqlalchemy import Sequence
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import select
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import column_property
from sqlalchemy.orm import declared_attr
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from slate.database.base import Base
from slate.models.record_change import WRITERS_FLOW

RECORD_NUMBER_SEQUENCE = Sequence('record_numbers', metadata=Base.metadata)


class Kind(enum.StrEnum):
    """Every kind of record, each one table. A dispatch on a kind names each member, so mypy finds the ones a new kind misses."""

    IDEA = 'idea'
    INITIATIVE = 'initiative'
    ISSUE = 'issue'
    PURSUIT = 'pursuit'


# The scale of each `priority` column kept as history, Linear's: 0 is no tier, and 1 the most urgent. No read serves it.
PRIORITY_TIERS = {0: 'none', 1: 'urgent', 2: 'high', 3: 'medium', 4: 'low'}


class RecordKind(Base):
    __tablename__ = 'record_kinds'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class Record(Base):
    """One number, and the kind of record that holds it."""

    __tablename__ = 'records'
    number: Mapped[int] = mapped_column(
        BigInteger, RECORD_NUMBER_SEQUENCE, primary_key=True, server_default=RECORD_NUMBER_SEQUENCE.next_value()
    )
    kind: Mapped[Kind] = mapped_column(Text, ForeignKey('record_kinds.name'), nullable=False)
    # Left unset, the `records_rank_at_end` trigger places the record one past the last, so every
    # way a row is inserted lands at the end.
    rank: Mapped[float] = mapped_column(Double, nullable=False, server_default=FetchedValue())
    # A person's pin, which sorts the record ahead of every score until it is unpinned or closed.
    # `pinned_session` is the agent session that pinned it, where one did. `pinned_via` is the ref of
    # what carried the person's pin into a service's filing, such as a capture they marked now.
    pinned_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pinned_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    pinned_session: Mapped[str | None] = mapped_column(Text, ForeignKey('agent_sessions.id'), nullable=True)
    pinned_via: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Someone asking that the record be checked next, ahead of its interval. The next check clears it.
    check_requested_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_requested_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    check_requested_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The flow of the work that created the record, set once by the write that created it.
    flow_id: Mapped[str | None] = mapped_column(Text, nullable=True, server_default=WRITERS_FLOW)
    # When a person promoted an idea into this record, and who: the idea under this number, or for an
    # initiative created under a number of its own, the idea whose `promoted` redirect leads here.
    promoted_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    promoted_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Worth per week in `benefit_unit`, the cost unit in force when it was judged. Null leaves the record
    # unscored, and so does a unit other than the one in force. The route writes all three together.
    # No check pairs them, because an undo writes each field back alone.
    benefit_per_week: Mapped[float | None] = mapped_column(Double, nullable=True)
    benefit_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    benefit_unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Only an upkeep finish writes these, once the effective score moves past the replace threshold.
    placed_score: Mapped[float | None] = mapped_column(Double, nullable=True)
    placed_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # The pair each kind's table references, so the kind it declares is the kind recorded here.
    __table_args__ = (
        UniqueConstraint('number', 'kind', name='uq_records_number_kind'),
        Index('idx_records_rank', 'rank'),
        CheckConstraint('benefit_per_week >= 0', name='record_benefit_is_not_negative'),
    )
    __mapper_args__ = {'eager_defaults': True}

    def __repr__(self) -> str:
        return f'Record(number={self.number!r}, kind={self.kind!r}, rank={self.rank!r})'


class NumberedRecord:
    """The columns that make a table one kind of planning record.

    A new row draws its number by creating its `records` row, so constructing one is enough. The
    unit of work inserts the `records` row first and copies its number across.
    """

    RECORD_KIND: ClassVar[Kind]
    # Each column whose committed text is scored for hard-to-read sentences, with the request field
    # it fills. Every kind declares it, empty where it has nothing to check, and the session listener
    # in `hard_to_read_sentence_checks/written_text.py` reads it from each kind in `KIND_MODELS`.
    CHECKED_TEXT: ClassVar[dict[str, str]]

    number: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)

    @declared_attr
    def record_kind(cls) -> Mapped[str]:
        return mapped_column(Text, nullable=False, server_default=cls.RECORD_KIND)

    @declared_attr
    def record(cls: type[NumberedRecord]) -> Mapped[Record]:
        return relationship(Record, foreign_keys=f'[{cls.__name__}.number, {cls.__name__}.record_kind]')

    @declared_attr
    def rank(cls: type[NumberedRecord]) -> Mapped[float]:
        """The record's rank, read with the row. A move writes `record.rank`."""
        return column_property(select(Record.rank).where(Record.number == cls.number).scalar_subquery())

    @declared_attr
    def pinned_ts(cls: type[NumberedRecord]) -> Mapped[dt.datetime | None]:
        """When a person pinned the record, read with the row. `services/record_pins.py` writes it on `record`."""
        return column_property(select(Record.pinned_ts).where(Record.number == cls.number).scalar_subquery())

    @declared_attr
    def placed_score(cls: type[NumberedRecord]) -> Mapped[float | None]:
        """The record's placed score, read with the row. An upkeep finish writes it, and the queue sorts slots by it."""
        return column_property(select(Record.placed_score).where(Record.number == cls.number).scalar_subquery())

    @declared_attr
    def pinned_by(cls: type[NumberedRecord]) -> Mapped[str | None]:
        return column_property(select(Record.pinned_by).where(Record.number == cls.number).scalar_subquery())

    @declared_attr
    def pinned_session(cls: type[NumberedRecord]) -> Mapped[str | None]:
        return column_property(select(Record.pinned_session).where(Record.number == cls.number).scalar_subquery())

    @declared_attr
    def pinned_via(cls: type[NumberedRecord]) -> Mapped[str | None]:
        return column_property(select(Record.pinned_via).where(Record.number == cls.number).scalar_subquery())

    @declared_attr
    def flow_id(cls: type[NumberedRecord]) -> Mapped[str | None]:
        return column_property(select(Record.flow_id).where(Record.number == cls.number).scalar_subquery())

    def __init__(self, **kwargs: Any) -> None:
        """`rank` places the new record; left out, it goes one past the last. `flow_id` names its flow; left out, it takes its writer's."""
        rank = kwargs.pop('rank', None)
        flow_id = kwargs.pop('flow_id', None)
        if 'record' not in kwargs and 'number' not in kwargs:
            given = {name: value for name, value in (('rank', rank), ('flow_id', flow_id)) if value is not None}
            kwargs['record'] = Record(kind=self.RECORD_KIND, **given)
        super().__init__(**kwargs)


def record_link(kind: Kind) -> tuple[CheckConstraint, ForeignKeyConstraint]:
    """The constraints a kind's `__table_args__` carries: its declared kind, and the link on both columns."""
    return (
        CheckConstraint(f"record_kind = '{kind}'", name='record_kind_is_declared'),
        ForeignKeyConstraint(['number', 'record_kind'], ['records.number', 'records.kind'], ondelete='CASCADE'),
    )
