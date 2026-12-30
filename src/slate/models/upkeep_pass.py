"""An upkeep pass: one reading of the change feed between two cursors, the findings it computed, and how it ended.

One pass is open at a time, under a lease that each write stamped with it renews, as a Kubernetes
`Lease` holds a leader. A pass ends `finished` once its runner calls finish, which moves the
cursor where the next pass opens. One whose lease ran out ends `abandoned` when the next opens, and its
writes stay stamped. `services/upkeep_passes.py` holds every write, and `docs/upkeep.md` says why.

A finding is something that the brief computed for an agent to judge: an overlap, a likely duplicate, a
number named without an edge, a cluster, a record due for a check, an issue naming no paths, or a
free issue reaching no pursuit. It stays `owed` until a write stamped with a pass settles it as
`written`, or the agent settles it as `left`. `key` names what
it is about, so a later pass carries an owed finding rather than raising it again.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from typing import Literal
from typing import get_args

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.record_change import RECORDED

PassState = Literal['open', 'finished', 'abandoned']
PASS_STATES: list[str] = list(get_args(PassState))

# The partial unique index holding one open pass, so two opens racing cannot both insert.
ONE_OPEN_PASS = 'uq_upkeep_passes_one_open'

FindingKind = Literal['overlap', 'duplicate', 'missing_edge', 'cluster', 'due', 'missing_paths', 'no_pursuit']
FINDING_KINDS: list[str] = list(get_args(FindingKind))
FindingState = Literal['owed', 'written', 'left']
FINDING_STATES: list[str] = list(get_args(FindingState))

# The prefixes of the `job_run_id` a pass's writes and an undo's writes carry in the audit trail.
PASS_STAMP = 'upkeep/'
UNDO_STAMP = 'upkeep-undo/'


def pass_stamp(pass_id: int) -> str:
    return f'{PASS_STAMP}{pass_id}'


def undo_stamp(pass_id: int) -> str:
    return f'{UNDO_STAMP}{pass_id}'


def checked_in(column: str, values: list[str]) -> str:
    return f'{column} IN ({", ".join(repr(value) for value in values)})'


class UpkeepPass(Base):
    __tablename__ = 'upkeep_passes'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    state: Mapped[PassState] = mapped_column(Text, nullable=False, server_default='open')
    # The caller that opened it, as its writes are signed. Only it may stamp a write with the pass.
    opened_by: Mapped[str] = mapped_column(Text, nullable=False)
    # The agent session that opened it, where the request named one.
    opened_session: Mapped[str | None] = mapped_column(Text, nullable=True)
    opened_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # Each stamped write moves it, so its moves are left out of the trail.
    lease_until_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, info={RECORDED: False})
    # The feed's range: after the from cursor, up to and including the to cursor, in one epoch.
    epoch_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('feed_epochs.id'), nullable=False)
    from_xact_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    from_row_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    to_xact_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    to_row_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # The last finished pass read an older epoch, so this one opened at its epoch's start.
    restored: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('false'))
    ended_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    # On an abandoned pass, the finished one whose finish counted its writes, so that pass's undo reverses them.
    credited_to_pass_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('upkeep_passes.id'), nullable=True)
    # What the finish counted, as `slate upkeep finish` printed it.
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    undone_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    undone_by: Mapped[str | None] = mapped_column(Text, nullable=True)

    # `read_due` is declared for `alembic check` and left out of the mapper, so the ORM neither selects
    # nor inserts it. The migration that drops it then runs while this release still serves.
    __table_args__ = (
        Column('read_due', Boolean, nullable=False, server_default=text('false')),
        CheckConstraint(checked_in('state', PASS_STATES), name='upkeep_pass_state_is_known'),
        CheckConstraint("(state = 'open') = (ended_ts IS NULL)", name='upkeep_pass_ending_is_whole'),
        Index(ONE_OPEN_PASS, text('(true)'), unique=True, postgresql_where=text("state = 'open'")),
    )
    __mapper_args__ = {'exclude_properties': ['read_due']}

    @property
    def stamp(self) -> str:
        return pass_stamp(self.id)

    def __repr__(self) -> str:
        return f'UpkeepPass(id={self.id!r}, state={self.state!r}, opened_by={self.opened_by!r})'


class UpkeepFinding(Base):
    __tablename__ = 'upkeep_findings'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[FindingKind] = mapped_column(Text, nullable=False)
    # Every record it names. A stamped write to any of them settles it, except where `SETTLED_ONLY_BY` names the write its kind needs.
    numbers: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'"))
    found_pass_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('upkeep_passes.id', ondelete='CASCADE'), nullable=False)
    # The latest pass whose brief carried it.
    briefed_pass_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('upkeep_passes.id', ondelete='CASCADE'), nullable=False)
    state: Mapped[FindingState] = mapped_column(Text, nullable=False, server_default='owed')
    settled_pass_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('upkeep_passes.id', ondelete='CASCADE'), nullable=True)
    settled_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why the agent left it, where it said.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(checked_in('kind', FINDING_KINDS), name='upkeep_finding_kind_is_known'),
        CheckConstraint(checked_in('state', FINDING_STATES), name='upkeep_finding_state_is_known'),
        CheckConstraint("(state = 'owed') = (settled_ts IS NULL)", name='upkeep_finding_settling_is_whole'),
        # One owed finding per key, so a later pass carries it rather than raising it twice.
        Index('uq_upkeep_findings_owed_key', 'key', unique=True, postgresql_where=text("state = 'owed'")),
        Index('idx_upkeep_findings_key', 'key'),
        # Every pass writes several, and each keeps its own settling, so the trail records none.
        {'info': {RECORDED: False}},
    )

    def __repr__(self) -> str:
        return f'UpkeepFinding(id={self.id!r}, key={self.key!r}, state={self.state!r})'
