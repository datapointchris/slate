"""What every reported moment spent, summed by span, UTC hour and kind.

A read that sums spend over every span, such as the focus's usage or an estimate's history, reads
these rows rather than every moment and amount. Triggers on `cost_moments` and `cost_amounts` keep
them equal to those tables' sums in the same transaction as each write: an amount added, grown or
deleted, a moment deleted, and a moment moved to another span or hour, including the move to no span
when its span is deleted. `amount_rows` counts the amount rows a bucket sums, and a bucket that
reaches zero is deleted, so a span with no reported moment has no row. `span_id` is null for what was
spent outside every worklog. These rows opt out of the audit trail, as the moments and amounts do.
"""

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import DateTime
from sqlalchemy import Double
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record_change import RECORDED


class SpanHourAmount(Base):
    __tablename__ = 'span_hour_amounts'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    span_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Each moment's date_trunc('hour', spent_ts, 'UTC'), which buckets it by UTC hour.
    spent_hour: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[float] = mapped_column(Double, nullable=False)
    amount_rows: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        Index('uq_span_hour_amounts_bucket', 'span_id', 'spent_hour', 'kind', unique=True, postgresql_nulls_not_distinct=True),
        Index('idx_span_hour_amounts_spent_hour', 'spent_hour'),
        Index('idx_span_hour_amounts_emptied', 'amount_rows', postgresql_where=text('amount_rows = 0')),
        {'info': {RECORDED: False}},
    )
