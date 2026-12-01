"""A stretch of the audit trail whose transaction ids come from one Postgres server, so a cursor orders within it.

A dump restored into a fresh server starts its transaction ids low, so the rows it writes would
sort below every cursor a reader stored. slate notices a trail whose highest `xact_id` is ahead
of the server and opens a new epoch. Its rows are those after `after_row_id`, and a cursor from an
older epoch answers 410 `feed_restored`. `services/change_feed.py` opens one, and
`docs/change-feed.md` says why.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import DateTime
from sqlalchemy import Identity
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record_change import RECORDED


class FeedEpoch(Base):
    __tablename__ = 'feed_epochs'
    # Bookkeeping for the feed itself, so its rows stay out of the trail it orders.
    __table_args__ = ({'info': {RECORDED: False}},)
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    started_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # The last trail row before the epoch. The epoch's rows are every one after it.
    after_row_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Why it opened: `migration` for the first, `restore` for one opened on a trail ahead of its server.
    reason: Mapped[str] = mapped_column(Text, nullable=False)

    def __repr__(self) -> str:
        return f'FeedEpoch(id={self.id!r}, after_row_id={self.after_row_id!r}, reason={self.reason!r})'
