"""The repos an issue's change reaches, one row per repo, each with the paths it changes there.

A member is `declared` where a person or a filing named it, and otherwise joined by the sha of the
commit whose link added it. `services/footprint.py` holds every write. Two triggers keep
`issues.repo` and `issues.paths` equal to the first declared member, by `joined_ts` and then
`repo`, so a release that still reads those columns reads each issue as this one wrote it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Text
from sqlalchemy import Uuid
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base

DECLARED = 'declared'


class FootprintMember(Base):
    __tablename__ = 'footprint_members'
    issue_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='CASCADE'), primary_key=True)
    # A repo registry name.
    repo: Mapped[str] = mapped_column(Text, primary_key=True)
    # Files and directories in `repo` the change reaches, normalized by `schemas.issue.normalized_path`.
    paths: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default=text("'{}'"))
    # `declared`, or the sha of the commit whose link added the member.
    joined_by: Mapped[str] = mapped_column(Text, nullable=False)
    joined_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))

    __table_args__ = (Index('idx_footprint_members_repo', 'repo'),)

    @property
    def is_declared(self) -> bool:
        return self.joined_by == DECLARED

    def __repr__(self):
        return f'FootprintMember(repo={self.repo!r}, paths={self.paths!r}, joined_by={self.joined_by!r})'


def declared_members(*members: tuple[str, Iterable[str]] | str) -> list[FootprintMember]:
    """Declared members for a new issue, each a repo alone or a repo with its paths, in the order given."""
    pairs = [(member, ()) if isinstance(member, str) else member for member in members]
    return [FootprintMember(repo=repo, paths=sorted(set(paths)), joined_by=DECLARED) for repo, paths in pairs]


def first_declared(members: Iterable[FootprintMember]) -> FootprintMember | None:
    """The member that `issues.repo` and an answer's `repo` and `paths` read: the first declared one, in footprint order."""
    return next((member for member in members if member.is_declared), None)
