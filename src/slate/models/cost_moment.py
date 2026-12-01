"""One moment a session reported spending at, and the span it was spent in.

A reporter names each moment by a key unique across sessions: a Claude Code transcript keys by
message id. A session continued under a new id repeats its parent's moments, so the session that
reports a key first holds it, and the key alone keys the row. What the moment spent is its rows in
`cost_amounts`, one per kind. Each report replaces its session's moments: it upserts every moment it
names and deletes the rest. The reporter's own record is their source, and `agent_sessions` audits
each report that changes them, so these rows opt out of the audit trail.
"""

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record_change import RECORDED


class CostMoment(Base):
    __tablename__ = 'cost_moments'
    # The reporter's key for the moment, unique across sessions, such as a provider's message id.
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[str] = mapped_column(Text, ForeignKey('agent_sessions.id', ondelete='CASCADE'), nullable=False)
    # When the moment was spent, on the reporter's clock. Placing it in a span compares it with the API's.
    spent_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The subagent whose transcript holds the moment. Null for the session's own.
    subagent: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The span holding the session at `spent_ts`. Null is time outside every worklog, the session's alone.
    span_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('worklog_spans.id', ondelete='SET NULL'), nullable=True)

    __table_args__ = (
        Index('idx_cost_moments_session_id', 'session_id'),
        Index('idx_cost_moments_span_id', 'span_id'),
        Index('idx_cost_moments_spent_ts', 'spent_ts'),
        {'info': {RECORDED: False}},
    )
