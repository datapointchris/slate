"""What one planning step's review caught on an initiative: its points accepted, changed and rejected.

A step's catch is its points accepted plus changed. Its cost is not stored here, because the
step's worklogs on the initiative already hold it. `services/step_recommendations.py` reads both,
and weighs each step's catch against its cost across initiatives. One row per initiative and step,
and a later write replaces the counts. The trail records each write, as a person's record.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.worklog import REVIEWED_STEPS

REVIEWED = ', '.join(f"'{step}'" for step in REVIEWED_STEPS)


class StepOutcome(Base):
    __tablename__ = 'step_outcomes'
    initiative_number: Mapped[int] = mapped_column(BigInteger, ForeignKey('records.number', ondelete='CASCADE'), primary_key=True)
    step: Mapped[str] = mapped_column(Text, ForeignKey('worklog_steps.name'), primary_key=True)
    accepted: Mapped[int] = mapped_column(Integer, nullable=False)
    changed: Mapped[int] = mapped_column(Integer, nullable=False)
    rejected: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    recorded_by: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint(f'step IN ({REVIEWED})', name='reviewed_step'),
        CheckConstraint('accepted >= 0 AND changed >= 0 AND rejected >= 0', name='counts_not_negative'),
    )

    @property
    def caught(self) -> int:
        return self.accepted + self.changed

    def __repr__(self) -> str:
        return f'StepOutcome(initiative_number={self.initiative_number!r}, step={self.step!r}, caught={self.caught!r})'
