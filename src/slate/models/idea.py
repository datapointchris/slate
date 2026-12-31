from __future__ import annotations

import datetime as dt
from uuid import UUID
from uuid import uuid7

from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Integer
from sqlalchemy import SmallInteger
from sqlalchemy import Text
from sqlalchemy import Uuid
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record import Kind
from slate.models.record import NumberedRecord
from slate.models.record import record_link


class Idea(NumberedRecord, Base):
    """Work nobody has taken on yet: what it is and the refs it rests on.

    An idea is never work, so it has no status. Promoting it turns it into an initiative or an
    issue under its own number.
    """

    RECORD_KIND = Kind.IDEA
    CHECKED_TEXT = {'title': 'slate.title'}

    __tablename__ = 'ideas'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A tier on the scale PRIORITY_TIERS in record.py names. Nothing orders by it and no read serves it.
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default='0')
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    updated_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # How many issues the idea's work would take once planned, one per session's change, as judged
    # from its description. `services/estimates.py` draws its estimate from completed work of that size.
    size_issues: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The SHA-256 of the description the size was judged from, so an edited description is due a new judgment.
    sized_description_hash: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        *record_link(RECORD_KIND),
        CheckConstraint('priority BETWEEN 0 AND 4', name='idea_priority_range'),
        CheckConstraint('size_issues >= 1', name='idea_size_issues_positive'),
    )

    def __repr__(self) -> str:
        return f'Idea(id={self.id!r}, number={self.number!r}, title={self.title!r})'
