"""A record's cost estimate: p10, p50 and p90 per declared kind, drawn from completed records like it.

slate writes a record's first estimate when the record is created, or at an upkeep pass's finish
where it holds none. A promotion writes a later one beside it, and so does each step a worklog
opens on an initiative. An edit that changes an open issue's likeness writes one too, and so does
a reopen. The first stays as written. Each estimate names the weights row whose kinds and unit it
counts in, the fitted set of constants it drew its records with, and how many records stood
behind it. Under `TOO_LITTLE_HISTORY` records the
percentiles stay null, and a read says so. An initiative's estimate from preflight on adds its
root issues' estimates to an estimate of its own steps, and names the issues. An issue's estimate
also keeps the compactions of each of its two halves, which the size gate prices.

slate derives every estimate and edits none, so the trail records neither table.
`services/estimates.py` writes them, and `docs/weights.md` says how the reference class is drawn.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Double
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from slate.database.base import Base
from slate.models.record_change import RECORDED

# Under this many records like it, an estimate holds no percentiles.
TOO_LITTLE_HISTORY = 5


class RecordEstimate(Base):
    __tablename__ = 'record_estimates'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    record_number: Mapped[int] = mapped_column(BigInteger, ForeignKey('records.number', ondelete='CASCADE'), nullable=False)
    estimated_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # The record's first estimate, which no later one replaces.
    first: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # The record's kind at the estimate. A promotion changes an idea's kind in place.
    record_kind: Mapped[str] = mapped_column(Text, nullable=False)
    # The weights row whose kinds and unit it counts in, or null for slate's defaults.
    weights_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('applied_weights.id'), nullable=True)
    # The fitted set of constants its reference class was drawn with, null for the code's constants.
    params_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('estimate_params.id'), nullable=True)
    unit: Mapped[str] = mapped_column(Text, nullable=False)
    # The step whose worklog opening wrote it, null for any estimate that a step opening did not write.
    step: Mapped[str | None] = mapped_column(Text, ForeignKey('worklog_steps.name'), nullable=True)
    # The completed records it was drawn from, nearest first. A summed estimate keeps those behind its own steps.
    like_numbers: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    # The issues whose estimates it adds to its own steps', kind by kind, null where it was drawn whole from `like_numbers`.
    summed_issues: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger), nullable=True)
    # The weighted cost in `unit` across those records, null under `TOO_LITTLE_HISTORY`.
    cost_p10: Mapped[float | None] = mapped_column(Double, nullable=True)
    cost_p50: Mapped[float | None] = mapped_column(Double, nullable=True)
    cost_p90: Mapped[float | None] = mapped_column(Double, nullable=True)
    # Each half of the issue's largest-session p50 compactions, which the size gate prices against the whole.
    # Null on an estimate of another kind, or where the estimate counts no compactions.
    compactions_session_p50_of_halves: Mapped[list[float] | None] = mapped_column(ARRAY(Double), nullable=True)
    # How many records' work held a compaction in the history it drew on, null where no record's had reported one.
    # An upkeep finish draws an open issue's estimate again once that count doubles.
    history_records_with_compactions: Mapped[int | None] = mapped_column(Integer, nullable=True)

    kinds: Mapped[list[RecordEstimateKind]] = relationship(
        back_populates='estimate', lazy='selectin', order_by='RecordEstimateKind.kind', cascade='all, delete-orphan'
    )

    __table_args__ = (
        Index('uq_record_estimates_first', 'record_number', unique=True, postgresql_where=text('first')),
        Index('idx_record_estimates_record', 'record_number', 'id'),
        CheckConstraint(
            '(cost_p50 IS NULL) = (cost_p10 IS NULL) AND (cost_p50 IS NULL) = (cost_p90 IS NULL)', name='estimate_cost_is_whole'
        ),
        {'info': {RECORDED: False}},
    )

    @property
    def records_like_it(self) -> int:
        return len(self.like_numbers)

    def __repr__(self) -> str:
        return f'RecordEstimate(record_number={self.record_number!r}, first={self.first!r}, cost_p50={self.cost_p50!r})'


class RecordEstimateKind(Base):
    """One declared kind's p10, p50 and p90 in one estimate."""

    __tablename__ = 'record_estimate_kinds'
    estimate_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('record_estimates.id', ondelete='CASCADE'), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    p10: Mapped[float] = mapped_column(Double, nullable=False)
    p50: Mapped[float] = mapped_column(Double, nullable=False)
    p90: Mapped[float] = mapped_column(Double, nullable=False)
    # How many of the estimate's records carried any of this kind.
    records_with_it: Mapped[int] = mapped_column(Integer, nullable=False)
    # The same percentiles of each record's largest single session. The size gate prices the compactions'. Null on a summed estimate.
    session_p10: Mapped[float | None] = mapped_column(Double, nullable=True)
    session_p50: Mapped[float | None] = mapped_column(Double, nullable=True)
    session_p90: Mapped[float | None] = mapped_column(Double, nullable=True)

    estimate: Mapped[RecordEstimate] = relationship(back_populates='kinds')

    __table_args__ = ({'info': {RECORDED: False}},)

    def __repr__(self) -> str:
        return f'RecordEstimateKind(estimate_id={self.estimate_id!r}, kind={self.kind!r}, p50={self.p50!r})'
