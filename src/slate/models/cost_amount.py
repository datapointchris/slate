"""One amount a session spent at one reported moment, in one kind, and the span it was spent in.

A reporter names each moment by a key unique across sessions: a Claude Code transcript keys by
message id. Each kind it reports at that moment is a row, so slate counts cost in whatever kinds a
deployment's weights declare. A kind that the weights leave out is kept, at weight 0. A session
continued under a new id repeats its parent's moments, so the session that reports a key first
holds it. Each report replaces its session's rows: it upserts every moment it names and deletes
the rest. The reporter's own record is their source, and `agent_sessions` audits each report that
changes them, so these rows opt out of the audit trail.
"""

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Double
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record_change import RECORDED


class CostAmount(Base):
    __tablename__ = 'cost_amounts'
    # The reporter's key for the moment, unique across sessions, such as a provider's message id.
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    # What the amount counts, such as `cache_read` or `hours`. The weights in force weigh it into one cost.
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[str] = mapped_column(Text, ForeignKey('agent_sessions.id', ondelete='CASCADE'), nullable=False)
    # When the amount was spent, on the reporter's clock. Placing it in a span compares it with the API's.
    spent_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The subagent whose transcript holds the moment. Null for the session's own.
    subagent: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[float] = mapped_column(Double, nullable=False)
    # The span holding the session at `spent_ts`. Null is time outside every worklog, the session's alone.
    span_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('worklog_spans.id', ondelete='SET NULL'), nullable=True)

    __table_args__ = (
        CheckConstraint('amount >= 0', name='amount_is_not_negative'),
        Index('idx_cost_amounts_session_id', 'session_id'),
        Index('idx_cost_amounts_span_id', 'span_id'),
        Index('idx_cost_amounts_spent_ts', 'spent_ts'),
        Index('idx_cost_amounts_kind', 'kind'),
        {'info': {RECORDED: False}},
    )
