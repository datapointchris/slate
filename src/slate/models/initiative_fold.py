"""What an initiative's fold moved, so `slate upkeep undo` can put it back.

A fold moves the initiative's issues, documents and artifacts into another, retires its number, and
leads the number there, as an idea's fold does. The initiative's own rows go with its number. This
keeps them whole, with every issue, document and artifact the fold moved. Undo then recreates the
rows, moves back each issue, document and artifact still in the target, and drops the redirect.
`services/initiative_folds.py` writes it.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger
from sqlalchemy import DateTime
from sqlalchemy import Identity
from sqlalchemy import Text
from sqlalchemy import Uuid
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base


class InitiativeFold(Base):
    __tablename__ = 'initiative_folds'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # The folded initiative's number, which now leads to `into_number`.
    number: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    into_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    folded_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    folded_by: Mapped[str] = mapped_column(Text, nullable=False)
    # The `records` and `initiatives` rows as they stood, each as `to_jsonb` wrote it.
    record_row: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    initiative_row: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    moved_issue_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid), nullable=False, server_default=text("'{}'"))
    moved_document_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False, server_default=text("'{}'"))
    moved_artifact_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False, server_default=text("'{}'"))
    undone_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    undone_by: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f'InitiativeFold(number={self.number!r}, into_number={self.into_number!r})'
