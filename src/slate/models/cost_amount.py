"""One amount a session spent at one reported moment, in one kind.

Each kind a reporter names at a moment is a row, so slate counts cost in whatever kinds a
deployment's weights declare. A kind that the weights leave out is kept, at weight 0. The moment's
session, time and span are its row in `cost_moments`, and deleting that row deletes these. A report
replaces each moment's kinds: a kind it no longer names is deleted, and no amount shrinks. These rows
opt out of the audit trail, as the moments do.
"""

from sqlalchemy import CheckConstraint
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
    key: Mapped[str] = mapped_column(Text, ForeignKey('cost_moments.key', ondelete='CASCADE'), primary_key=True)
    # What the amount counts, such as `cache_read` or `hours`. The weights in force weigh it into one cost.
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    amount: Mapped[float] = mapped_column(Double, nullable=False)

    __table_args__ = (
        CheckConstraint('amount >= 0', name='amount_is_not_negative'),
        Index('idx_cost_amounts_kind', 'kind'),
        {'info': {RECORDED: False}},
    )
