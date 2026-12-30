"""What one event costs a session, by kind, as the warehouse last measured it over a window: the rates a price reads.

Each row is one event under one run kind. An event is a session's start up to its first edit, a
compaction from its summary call up to the session's next edit, or one review round. A run kind is the queued
run's kind, such as `worker.build`, the empty string for a person's session, or null for every run
kind at once. A price reads the row for its run kind, and the null row where none matches.

A push sets each row it names and keeps every other. The trail records each change, so it holds
every rate a price ever read. `services/cost_rates.py` writes them, and `docs/weights.md` says how
a price reads them.
"""

from __future__ import annotations

import datetime as dt
from typing import Final
from typing import Literal

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base

CostEvent = Literal['session_start', 'compaction', 'review_round']
SESSION_START: Final = 'session_start'
COMPACTION: Final = 'compaction'
REVIEW_ROUND: Final = 'review_round'
COST_EVENTS: tuple[CostEvent, ...] = (SESSION_START, COMPACTION, REVIEW_ROUND)


class CostRate(Base):
    __tablename__ = 'cost_rates'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    event: Mapped[CostEvent] = mapped_column(Text, nullable=False)
    # The queued run's kind, '' for a person's session, or null for the rate across every run kind.
    run_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The window the warehouse measured the rate over.
    window_start_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # How many events stood behind the percentiles.
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Each kind's amount at the 50th and 90th percentile of one event, by kind name.
    p50: Mapped[dict[str, float]] = mapped_column(JSONB, nullable=False)
    p90: Mapped[dict[str, float]] = mapped_column(JSONB, nullable=False)
    pushed_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # The caller whose push set it: a person's username, else their `sub`, or a service's client id.
    pushed_by: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index('uq_cost_rates_event_run_kind', 'event', 'run_kind', unique=True, postgresql_nulls_not_distinct=True),
        CheckConstraint(f'event IN ({", ".join(repr(event) for event in COST_EVENTS)})', name='cost_rate_event_is_declared'),
        CheckConstraint('count >= 1', name='cost_rate_counts_an_event'),
        CheckConstraint('window_start_ts < window_end_ts', name='cost_rate_window_is_ordered'),
    )

    def __repr__(self) -> str:
        return f'CostRate(event={self.event!r}, run_kind={self.run_kind!r}, count={self.count!r})'
