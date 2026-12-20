"""A worklog is one go at one record: the sessions that joined it, what it produced, and how it ended.

A worklog is named under its record's number, so `1991.2` is the second worklog on 1991. Holding a
claim opens one, and `worklogs start` opens one with no hold. A claim is on one worklog at a time, and
moves to one its session starts or joins on the record, or to the next step's that `claims advance`
opens. The claim ending, the record closing, `claims advance` or `worklogs finish` ends it, and
`outcome` says which.

A session joins a worklog for a span of time. A session is in at most one worklog at a time, so its
spans never overlap, and its time outside every span is its own. `services/worklogs.py` holds every
write, and `services/worklog_views.py` derives each worklog's state and stage on read.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal
from typing import get_args

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import Column
from sqlalchemy import ColumnElement
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import ScalarSelect
from sqlalchemy import Select
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.ext.hybrid import hybrid_method
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from slate.database.base import Base
from slate.models.claim import CLAIM_ENDINGS
from slate.models.claim import Claim
from slate.models.record import Record

# `finished` is `worklogs finish`, or `claims advance` to a later step, ending it with its step
# done. `moved_back` is `claims advance` to an earlier step ending it with its step undone, while
# the claim goes on. Every other outcome is the ending of the claim it was on, or the closing status
# its record reached.
WORKLOG_FINISHED = 'finished'
WORKLOG_MOVED_BACK = 'moved_back'
WORKLOG_OUTCOMES = [WORKLOG_FINISHED, WORKLOG_MOVED_BACK, *CLAIM_ENDINGS]
# The outcomes that end a worklog with its step done, so the step reads as checked: finished, its
# idea promoted, or its record completed. A release hands the step back unfinished, so `released`
# checks nothing, and a release naming its step finished ends the worklog `finished`. Every other
# outcome checks nothing, so an outcome added to the vocabulary checks nothing until it is named here.
STEP_PERFORMING_OUTCOMES = (WORKLOG_FINISHED, 'promoted', 'completed')

# The step of a record's life a worklog performed, in the order `worklog_steps.position` holds.
StepName = Literal['shape', 'design', 'preflight', 'build', 'retro']
WORKLOG_STEPS: list[str] = list(get_args(StepName))
# The step an initiative's issues carry, and the steps on either side of it, in order.
BUILD: StepName = 'build'
STEPS_BEFORE_BUILD: tuple[StepName, ...] = get_args(StepName)[: WORKLOG_STEPS.index(BUILD)]
STEPS_AFTER_BUILD: tuple[StepName, ...] = get_args(StepName)[WORKLOG_STEPS.index(BUILD) + 1 :]
# The step that checks a designed record can run and plans its build.
PREFLIGHT: StepName = 'preflight'
# The steps every initiative runs, each with why it cannot be marked as one it will not run.
ALWAYS_PLANNED_STEPS: dict[StepName, str] = {
    PREFLIGHT: 'work large enough to be an initiative needs one',
    BUILD: "an initiative's issues are its build",
}
# The steps an initiative may mark as ones it will not run.
OPTIONAL_STEPS: list[str] = [step for step in WORKLOG_STEPS if step not in ALWAYS_PLANNED_STEPS]
# The steps whose review records an outcome: every step but build, whose issues pull requests judge.
ReviewedStep = Literal['shape', 'design', 'preflight', 'retro']
REVIEWED_STEPS: tuple[ReviewedStep, ...] = get_args(ReviewedStep)
if list(REVIEWED_STEPS) != [step for step in WORKLOG_STEPS if step != BUILD]:
    raise RuntimeError(f'ReviewedStep names {REVIEWED_STEPS}; it holds every step of StepName but {BUILD}, in order')


def estimate_column(kind: str) -> str:
    """The `worklogs` column holding a preflight's estimate of one kind that `TokenEstimate` names."""
    return f'estimated_{kind}_tokens'


ESTIMATED_TOKEN_KINDS = ('uncached_input', 'cache_write', 'cache_read', 'output')


# What a worklog produced, and the stage each brings it to, in the order a change reaches main. A
# plan document written in it is `planned`. A landing is a commit or a pull request reaching the
# main branch. A worklog that produced nothing is started.
LinkKindName = Literal['commit', 'pull_request', 'landing']
WorklogStage = Literal['started', 'planned', 'committed', 'pull_request', 'landed']
STAGE_OF_LINK: dict[LinkKindName, WorklogStage] = {'commit': 'committed', 'pull_request': 'pull_request', 'landing': 'landed'}
WORKLOG_LINK_KINDS: list[str] = list(STAGE_OF_LINK)
WORKLOG_PLANNED: WorklogStage = 'planned'
WORKLOG_STAGES: tuple[WorklogStage, ...] = ('started', WORKLOG_PLANNED, *STAGE_OF_LINK.values())

# The partial unique index that keeps a session in one worklog at a time.
ONE_OPEN_SPAN_PER_SESSION = 'uq_worklog_spans_one_open_per_session'


class WorklogOutcome(Base):
    __tablename__ = 'worklog_outcomes'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class WorklogStep(Base):
    __tablename__ = 'worklog_steps'
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    # The order a record goes through the steps, and a lane draws them in.
    position: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)


class WorklogLinkKind(Base):
    __tablename__ = 'worklog_link_kinds'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class Worklog(Base):
    __tablename__ = 'worklogs'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    record_number: Mapped[int] = mapped_column(BigInteger, ForeignKey('records.number', ondelete='CASCADE'), nullable=False)
    # The nth worklog on its record, counting from one.
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    # The claim it is worked under: the one whose hold opened it, or whose session started or joined it
    # since, which takes it from the worklog the claim was on. Null on one no claim is on.
    claim_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('claims.id', ondelete='CASCADE'), nullable=True, unique=True)
    opened_by: Mapped[str] = mapped_column(Text, nullable=False)
    step: Mapped[str | None] = mapped_column(Text, ForeignKey('worklog_steps.name'), nullable=True)
    # The worklog that `claims advance` or `claims adopt` ended to open this one, under the same claim's work.
    follows_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('worklogs.id', ondelete='SET NULL'), nullable=True)
    started_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    ended_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(Text, ForeignKey('worklog_outcomes.name'), nullable=True)
    # Who ended it. Null when its claim expired, which nobody ended.
    ended_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Its record's flow, whatever flow the session that opened it worked under, since a worklog is one go at that record's work.
    flow_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    record: Mapped[Record] = relationship(Record)
    claim: Mapped[Claim | None] = relationship(Claim, back_populates='worklog')
    spans: Mapped[list[WorklogSpan]] = relationship(back_populates='worklog', order_by='(WorklogSpan.started_ts, WorklogSpan.id)')
    links: Mapped[list[WorklogLink]] = relationship(back_populates='worklog', order_by='(WorklogLink.linked_ts, WorklogLink.id)')

    # A preflight's estimate by kind, held only by worklogs from before an estimate became the record's
    # own. Each is declared for `alembic check` and left out of the mapper, so the migration that drops
    # it runs while this release still serves.
    __mapper_args__ = {'exclude_properties': [estimate_column(kind) for kind in ESTIMATED_TOKEN_KINDS]}
    __table_args__ = (
        *(Column(estimate_column(kind), BigInteger, nullable=True) for kind in ESTIMATED_TOKEN_KINDS),
        UniqueConstraint('record_number', 'sequence', name='uq_worklogs_one_per_sequence_on_a_record'),
        CheckConstraint('sequence >= 1', name='sequence_counts_from_one'),
        CheckConstraint('(ended_ts IS NULL) = (outcome IS NULL)', name='worklog_outcome_is_whole'),
        CheckConstraint('ended_by IS NULL OR ended_ts IS NOT NULL', name='worklog_ended_by_only_when_ended'),
        CheckConstraint(
            'estimated_uncached_input_tokens >= 0 AND estimated_cache_write_tokens >= 0'
            ' AND estimated_cache_read_tokens >= 0 AND estimated_output_tokens >= 0',
            name='estimated_tokens_are_not_negative',
        ),
    )

    @property
    def name(self) -> str:
        return f'{self.record_number}.{self.sequence}'

    # A worklog is live, expired or ended, one at a time. Each SQL form reads `claims`, so a query
    # filtering on one outer-joins the worklog's claim.

    @hybrid_method
    def is_live(self, now: dt.datetime) -> bool:
        """Under way at `now`: unended, and the claim that opened it, if any, still holding."""
        return self.ended_ts is None and (self.claim is None or self.claim.is_live(now))

    @is_live.expression
    @classmethod
    def _is_live_expression(cls, now: dt.datetime) -> ColumnElement[bool]:
        return and_(cls.ended_ts.is_(None), or_(cls.claim_id.is_(None), Claim.is_live(now)))

    @hybrid_method
    def is_expired(self, now: dt.datetime) -> bool:
        """Unended under a claim that ran out by `now`, which the next write finding the claim ends."""
        return self.ended_ts is None and self.claim is not None and self.claim.is_expired(now)

    @is_expired.expression
    @classmethod
    def _is_expired_expression(cls, now: dt.datetime) -> ColumnElement[bool]:
        return and_(cls.ended_ts.is_(None), Claim.is_expired(now))

    @hybrid_property
    def is_ended(self) -> bool:
        """History: ended itself, or the claim that opened it ended without ending it."""
        return self.ended_ts is not None or (self.claim is not None and self.claim.ended_ts is not None)

    @is_ended.inplace.expression
    @classmethod
    def _is_ended_expression(cls) -> ColumnElement[bool]:
        return or_(cls.ended_ts.is_not(None), Claim.ended_ts.is_not(None))

    @hybrid_method
    def held_until(self, now: dt.datetime) -> dt.datetime | None:
        """When it stopped being under way, as of `now`: its end, else where its claim stopped holding. None while under way."""
        if self.ended_ts is not None:
            return self.ended_ts
        return None if self.claim is None else self.claim.stopped_holding_at(now)

    @held_until.expression
    @classmethod
    def _held_until_expression(cls, now: dt.datetime) -> ColumnElement[dt.datetime | None]:
        return func.coalesce(cls.ended_ts, Claim.stopped_holding_at(now))

    def __repr__(self) -> str:
        return f'Worklog(name={self.name!r}, outcome={self.outcome!r})'


class WorklogSpan(Base):
    """One session's time in one worklog, from joining it until it left or the worklog ended."""

    __tablename__ = 'worklog_spans'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    worklog_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('worklogs.id', ondelete='CASCADE'), nullable=False)
    session_id: Mapped[str] = mapped_column(Text, ForeignKey('agent_sessions.id'), nullable=False)
    # Where the session worked when it joined.
    directory: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    ended_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    worklog: Mapped[Worklog] = relationship(back_populates='spans')

    @hybrid_method
    def held_until(self, now: dt.datetime) -> dt.datetime | None:
        """When the span stopped holding the session's time, as of `now`, or None while it still holds it.

        A span outliving its worklog's claim stopped where the claim stopped holding, though no write
        has ended it yet. The SQL form reads `claims`, so a query on it joins the span's worklog and
        outer-joins that worklog's claim.
        """
        if self.ended_ts is not None:
            return self.ended_ts
        claim = self.worklog.claim
        return None if claim is None else claim.stopped_holding_at(now)

    @held_until.expression
    @classmethod
    def _held_until_expression(cls, now: dt.datetime) -> ColumnElement[dt.datetime | None]:
        return func.coalesce(cls.ended_ts, Claim.stopped_holding_at(now))

    @classmethod
    def is_open_for(cls, session_id: str) -> ColumnElement[bool]:
        """The span the session is in now. The partial unique index allows one per session."""
        return and_(cls.session_id == session_id, cls.ended_ts.is_(None))

    __table_args__ = (
        CheckConstraint('ended_ts IS NULL OR ended_ts >= started_ts', name='span_ends_after_it_starts'),
        Index(ONE_OPEN_SPAN_PER_SESSION, 'session_id', unique=True, postgresql_where=text('ended_ts IS NULL')),
        Index('idx_worklog_spans_session_id', 'session_id'),
        Index('idx_worklog_spans_worklog_id', 'worklog_id'),
    )


class WorklogLink(Base):
    """A commit, pull request or landing a worklog produced, stored as given and never followed."""

    __tablename__ = 'worklog_links'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    worklog_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('worklogs.id', ondelete='CASCADE'), nullable=False)
    kind: Mapped[str] = mapped_column(Text, ForeignKey('worklog_link_kinds.name'), nullable=False)
    # A commit's sha, or a pull request's URL.
    ref: Mapped[str] = mapped_column(Text, nullable=False)
    repo: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The session it came from, when one made it.
    session_id: Mapped[str | None] = mapped_column(Text, ForeignKey('agent_sessions.id'), nullable=True)
    linked_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    linked_by: Mapped[str] = mapped_column(Text, nullable=False)

    worklog: Mapped[Worklog] = relationship(back_populates='links')

    __table_args__ = (UniqueConstraint('worklog_id', 'kind', 'ref', name='uq_worklog_links_one_per_ref'),)


def with_worklog_claim[*Columns](query: Select[*Columns]) -> Select[*Columns]:
    """Outer-join the claim of the worklog `query` already reads, which each SQL form of a worklog's or span's state reads."""
    return query.outerjoin(Claim, Worklog.claim_id == Claim.id)


def held_worklog_flow(session_id: str) -> ScalarSelect[str | None]:
    """The flow of the worklog the session is in now, null where it is in none."""
    return select(Worklog.flow_id).join(Worklog.spans).where(WorklogSpan.is_open_for(session_id)).scalar_subquery()
