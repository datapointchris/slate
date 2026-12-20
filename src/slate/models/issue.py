from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from typing import Literal
from typing import get_args
from uuid import UUID
from uuid import uuid7

from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import Column
from sqlalchemy import Date
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import SmallInteger
from sqlalchemy import Text
from sqlalchemy import Uuid
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.sql.schema import SchemaItem

from slate.database.base import Base
from slate.models.footprint_member import FOOTPRINT_ORDER
from slate.models.footprint_member import FootprintMember
from slate.models.record import Kind
from slate.models.record import NumberedRecord
from slate.models.record import record_link
from slate.models.record_change import KNOWN_BY
from slate.models.record_change import RECORDED

if TYPE_CHECKING:
    from slate.models.initiative import Initiative

# Whether anyone is working an open issue is its live claim, never a status. `incoming` holds a
# filing until someone accepts it into the queue.
ISSUE_STATUSES = ['incoming', 'open', 'completed', 'canceled']
CLOSED_ISSUE_STATUSES = ['completed', 'canceled']

# `decision` is the one type that changes what happens to an issue: it waits on
# a person, so the queue lists it at step `decide` and an agent builds the rest.
ISSUE_TYPES = ['bug', 'feature', 'task', 'chore', 'decision']

# What an issue dependency holds until the issue it names closes, as `IssueDependency` says.
DependencyHolds = Literal['start', 'merge']
DEPENDENCY_HOLDS: list[str] = list(get_args(DependencyHolds))
HOLDS_START: DependencyHolds = 'start'
HOLDS_MERGE: DependencyHolds = 'merge'


class IssueStatus(Base):
    __tablename__ = 'issue_statuses'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class IssueType(Base):
    __tablename__ = 'issue_types'
    name: Mapped[str] = mapped_column(Text, primary_key=True)


class Issue(NumberedRecord, Base):
    """A unit of software work, written for the agent that will do it.

    `id` is the key and `number` is the handle a person or an agent types. The
    number is its row in `records`, so a bare number names one record of any kind.

    `services/issue_readiness.py` derives its readiness and its place
    in the queue, and `services/fractional_rank.py` moves its record's rank.

    Who is working it is its claim, a row in `claims` on its number.
    """

    RECORD_KIND = Kind.ISSUE

    __tablename__ = 'issues'
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    # Facts the agent cannot find in the repo. What the repo already says costs
    # tokens on every read and adds nothing.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How to tell the work is done. Nothing enforces it; whoever completes the
    # issue checks it.
    acceptance: Mapped[str | None] = mapped_column(Text, nullable=True)
    type: Mapped[str] = mapped_column(Text, ForeignKey('issue_types.name'), nullable=False, server_default='task')
    status: Mapped[str] = mapped_column(Text, ForeignKey('issue_statuses.name'), nullable=False, server_default='open')
    # Why the issue was canceled. Completed work says what it shipped in a comment.
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A tier on the scale PRIORITY_TIERS in record.py names. Nothing orders by it and no read serves it.
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default='0')
    # A calendar day. The issue stays out of the ready queue until the day
    # arrives in the reader's zone, and does not count as blocked meanwhile.
    deferred_until_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    # False keeps the issue from an unattended fix. Its initiative's false does too.
    # An issue starts false and is opened to one by setting it true.
    autofix: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text('false'))
    initiative_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey('initiatives.id', ondelete='SET NULL'), nullable=True, index=True)
    # A parent is work too large for one issue, split into children. While any
    # child is open the parent is not ready and cannot be completed.
    parent_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='SET NULL'), nullable=True, index=True)
    # Provenance only: found while working the other issue, and never gated by it.
    discovered_from_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='SET NULL'), nullable=True)
    duplicate_of_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='SET NULL'), nullable=True)
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    updated_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # When the issue reached completed or canceled. Null on a closed issue means
    # the time is unknown, which is never inferred from `updated_ts`.
    closed_ts: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Who closed it: the actor the client named, else the signed-in user's email.
    # Stamped and cleared with `closed_ts`. Null on a closed issue means unknown.
    closed_by: Mapped[str | None] = mapped_column(Text, nullable=True)

    initiative: Mapped[Initiative | None] = relationship('Initiative', back_populates='issues')
    parent: Mapped[Issue | None] = relationship('Issue', remote_side='Issue.id', foreign_keys=[parent_id], back_populates='children')
    children: Mapped[list[Issue]] = relationship('Issue', foreign_keys=[parent_id], back_populates='parent', order_by='Issue.rank')
    discovered_from: Mapped[Issue | None] = relationship('Issue', remote_side='Issue.id', foreign_keys=[discovered_from_id])
    duplicate_of: Mapped[Issue | None] = relationship('Issue', remote_side='Issue.id', foreign_keys=[duplicate_of_id])
    dependencies: Mapped[list[IssueDependency]] = relationship(
        'IssueDependency', foreign_keys='IssueDependency.issue_id', back_populates='issue', cascade='all, delete-orphan'
    )
    dependents: Mapped[list[IssueDependency]] = relationship(
        'IssueDependency', foreign_keys='IssueDependency.depends_on_id', back_populates='depends_on', cascade='all, delete-orphan'
    )
    label_assignments: Mapped[list[IssueLabelAssignment]] = relationship(
        'IssueLabelAssignment', back_populates='issue', cascade='all, delete-orphan'
    )
    labels: Mapped[list[IssueLabel]] = relationship(
        'IssueLabel', secondary='issue_label_assignments', viewonly=True, order_by='IssueLabel.slug'
    )
    # Every repo the change reaches, in footprint order. A new issue's members are added through it, and
    # `services/footprint.py` writes every later change with statements of its own.
    footprint: Mapped[list[FootprintMember]] = relationship(
        FootprintMember,
        order_by=FOOTPRINT_ORDER,
        cascade='all, delete-orphan',
        passive_deletes=True,
    )

    # `repo` and `paths` are declared for `alembic check` and left out of the mapper, so the ORM neither
    # selects nor writes them. Triggers keep them equal to the first declared footprint member for a
    # reader of the columns. Leaving them out of the mapper lets the migration that drops them run
    # while this code serves. The trail leaves them out, because each change reaches it as the member row's.
    __mapper_args__ = {'exclude_properties': ['repo', 'paths']}
    __table_args__: tuple[SchemaItem, ...] = (
        *record_link(RECORD_KIND),
        Column('repo', Text, nullable=True, index=True, info={RECORDED: False}),
        Column('paths', ARRAY(Text), nullable=False, server_default=text("'{}'"), info={RECORDED: False}),
        CheckConstraint('priority BETWEEN 0 AND 4', name='issue_priority_range'),
        CheckConstraint(
            "status <> 'canceled' OR status_reason IS NOT NULL OR duplicate_of_id IS NOT NULL",
            name='issue_canceled_requires_reason',
        ),
        CheckConstraint("status_reason IS NULL OR status = 'canceled'", name='issue_reason_only_when_canceled'),
        CheckConstraint("closed_ts IS NULL OR status IN ('completed', 'canceled')", name='issue_closed_ts_only_when_closed'),
        CheckConstraint("closed_by IS NULL OR status IN ('completed', 'canceled')", name='issue_closed_by_only_when_closed'),
        CheckConstraint("duplicate_of_id IS NULL OR status = 'canceled'", name='issue_duplicate_only_when_canceled'),
        CheckConstraint('parent_id IS NULL OR parent_id <> id', name='issue_not_own_parent'),
        CheckConstraint('discovered_from_id IS NULL OR discovered_from_id <> id', name='issue_not_discovered_from_itself'),
        CheckConstraint('duplicate_of_id IS NULL OR duplicate_of_id <> id', name='issue_not_duplicate_of_itself'),
        Index('idx_issues_status', 'status'),
    )

    @property
    def is_closed(self) -> bool:
        return self.status in CLOSED_ISSUE_STATUSES

    def __repr__(self):
        return f'Issue(number={self.number!r}, title={self.title!r}, status={self.status!r})'


class IssueDependency(Base):
    """`issue_id` waits on `depends_on_id` closing, for what `holds` names.

    A `start` edge blocks the issue until `depends_on_id` closes. A `merge` edge leaves
    it ready, and holds only the merge of its pull request. A parent's open children keep
    an issue out of the ready queue without setting `is_blocked`.
    `services/issue_readiness.py` says what does set it.
    """

    __tablename__ = 'issue_dependencies'
    issue_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='CASCADE'), primary_key=True)
    depends_on_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='CASCADE'), primary_key=True)
    holds: Mapped[DependencyHolds] = mapped_column(Text, nullable=False, default=HOLDS_START, server_default=HOLDS_START)

    issue: Mapped[Issue] = relationship('Issue', foreign_keys=[issue_id], back_populates='dependencies')
    depends_on: Mapped[Issue] = relationship('Issue', foreign_keys=[depends_on_id], back_populates='dependents')

    __table_args__ = (
        CheckConstraint('issue_id <> depends_on_id', name='issue_no_self_dependency'),
        CheckConstraint(f'holds IN ({", ".join(repr(holds) for holds in DEPENDENCY_HOLDS)})', name='issue_dependency_holds_is_known'),
        Index('idx_issue_dependencies_depends_on', 'depends_on_id'),
    )

    def __repr__(self):
        return f'IssueDependency(issue_id={self.issue_id!r}, depends_on_id={self.depends_on_id!r}, holds={self.holds!r})'


class IssueLabel(Base):
    """One value in the closed label vocabulary, keyed by its slug.

    A label must exist before an issue can carry it, so a misspelling is refused
    rather than becoming a second label. Labels sharing a `group_slug` exclude
    each other: an issue carries at most one label from each group.
    """

    __tablename__ = 'issue_labels'
    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    group_slug: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name='issue_label_slug_shape'),
        CheckConstraint("group_slug IS NULL OR group_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name='issue_label_group_slug_shape'),
        {'info': {KNOWN_BY: 'slug'}},
    )

    def __repr__(self):
        return f'IssueLabel(slug={self.slug!r}, group_slug={self.group_slug!r})'


class IssueLabelAssignment(Base):
    __tablename__ = 'issue_label_assignments'
    issue_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey('issues.id', ondelete='CASCADE'), primary_key=True)
    label_id: Mapped[int] = mapped_column(Integer, ForeignKey('issue_labels.id', ondelete='CASCADE'), primary_key=True)

    issue: Mapped[Issue] = relationship('Issue', back_populates='label_assignments')
    label: Mapped[IssueLabel] = relationship('IssueLabel')

    __table_args__ = (Index('idx_issue_label_assignments_label', 'label_id'),)
