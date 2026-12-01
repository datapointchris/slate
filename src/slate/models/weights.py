"""Each weights file a deployment applied: its cost unit and kinds, its score weights, and the sha256 of its bytes.

The newest row is in force, and every earlier one stays, as each focus does. With no row, slate's
defaults hold: unit `units`, one kind `units` at weight 1. A set writes a row, so the trail
records each change and the next upkeep pass rescores the work under it. `docs/weights.md` says
why the weights are rows rather than settings.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Identity
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base


class AppliedWeights(Base):
    __tablename__ = 'applied_weights'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    applied_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # The caller that applied it: a person's username, else their `sub`, or a service's client id.
    applied_by: Mapped[str] = mapped_column(Text, nullable=False)
    # The sha256 of the file's bytes, in hex, as `sha256sum` prints it.
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    # The file as it was sent, so a later reader sees its comments too.
    file: Mapped[str] = mapped_column(Text, nullable=False)
    # The name every view prints for one unit of cost.
    unit: Mapped[str] = mapped_column(Text, nullable=False)
    # Where the weights came from, so no number stands unexplained.
    basis: Mapped[str] = mapped_column(Text, nullable=False)
    # Each declared cost kind's weight into one cost in `unit`.
    kinds: Mapped[dict[str, float]] = mapped_column(JSONB, nullable=False)
    # The weight of each score factor, and the replace threshold.
    score: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name='applied_weights_digest_is_sha256'),)

    def __repr__(self) -> str:
        return f'AppliedWeights(id={self.id!r}, unit={self.unit!r}, digest={self.digest[:12]!r})'
