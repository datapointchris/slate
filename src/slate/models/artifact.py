"""A record's artifacts, files of any type such as a page sketch or a built screenshot, each a series of versions.

An artifact is named on its record, as a document is, so `6649/home-page` is record 6649's
`home-page`. Writing it adds the next version, and no write changes a version's bytes. Each version
keeps its bytes in a row of its own, beside who wrote it, the agent session that did, the worklog
that session was in, and the sha256 of its bytes, which names the version as an OCI registry names
a blob. A version may name the version of another artifact it was built to, as a screenshot names
the HTML it was built from.

The bytes sit in Postgres, as Fossil keeps every file it versions in one SQLite database. That fits
files of a few hundred kilobytes, which is what a build makes. `artifact_contents` stays out of the
audit trail, because a trail row would copy every byte, and its `artifact_versions` row is audited.

A record's delete refuses while the record holds an artifact. Code that knows of artifacts deletes
them first, by name, and the delete's answer names them. Code that predates them fails instead of
cascading them away, so a revert, or the release before during a rollout, keeps their bytes.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import ForeignKeyConstraint
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import LargeBinary
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from slate.database.base import Base
from slate.models.document import DOCUMENT_NAME_PATTERN
from slate.models.record_change import RECORDED
from slate.models.record_change import WRITERS_FLOW

# What `content_digest` holds: the algorithm, then the lowercase hex of the stored bytes.
CONTENT_DIGEST_PATTERN = '^sha256:[0-9a-f]{64}$'


class Artifact(Base):
    __tablename__ = 'artifacts'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    record_number: Mapped[int] = mapped_column(BigInteger, ForeignKey('records.number', ondelete='RESTRICT'), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))

    versions: Mapped[list[ArtifactVersion]] = relationship(
        back_populates='artifact', order_by='ArtifactVersion.version', foreign_keys='ArtifactVersion.artifact_id'
    )

    __table_args__ = (
        UniqueConstraint('record_number', 'name', name='uq_artifacts_one_name_on_a_record'),
        CheckConstraint(f"name ~ '{DOCUMENT_NAME_PATTERN}'", name='name_shape'),
    )

    @property
    def address(self) -> str:
        return f'{self.record_number}/{self.name}'

    def __repr__(self) -> str:
        return f'Artifact(address={self.address!r})'


class ArtifactVersion(Base):
    """One version of an artifact: its type, size and digest, what it was built to, and who wrote it from where.

    Its bytes sit in `artifact_contents`.
    """

    __tablename__ = 'artifact_versions'
    artifact_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('artifacts.id', ondelete='CASCADE'), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The media type the write sent as its Content-Type, which the content read answers under.
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    byte_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # `sha256:<hex>` over the stored bytes, computed by the API. The content read answers it as its ETag.
    content_digest: Mapped[str] = mapped_column(Text, nullable=False)
    # The version of another artifact this one was built to, as a screenshot names the page it shows. Both null where
    # none, and both cleared when that version's record is deleted.
    built_to_artifact_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    built_to_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # That version's address when this one was written, as `6649/home-html@2`, kept after a delete clears the link.
    built_to_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The caller's actor, as `bind_actor` records it.
    written_by: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[str | None] = mapped_column(Text, ForeignKey('agent_sessions.id'), nullable=True)
    # The worklog the session was in when it wrote the version. Null when it was in none, or no session wrote it.
    worklog_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('worklogs.id', ondelete='SET NULL'), nullable=True)
    written_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # The flow of the write that added it, never copied from its record's.
    flow_id: Mapped[str | None] = mapped_column(Text, nullable=True, server_default=WRITERS_FLOW)

    artifact: Mapped[Artifact] = relationship(back_populates='versions', foreign_keys=[artifact_id])

    __table_args__ = (
        ForeignKeyConstraint(
            ['built_to_artifact_id', 'built_to_version'],
            ['artifact_versions.artifact_id', 'artifact_versions.version'],
            ondelete='SET NULL',
            name='fk_artifact_versions_built_to',
        ),
        CheckConstraint('version >= 1', name='version_counts_from_one'),
        CheckConstraint('byte_count >= 1', name='version_holds_bytes'),
        CheckConstraint(f"content_digest ~ '{CONTENT_DIGEST_PATTERN}'", name='content_digest_shape'),
        CheckConstraint('(built_to_artifact_id IS NULL) = (built_to_version IS NULL)', name='built_to_whole'),
        CheckConstraint('built_to_artifact_id IS NULL OR built_to_address IS NOT NULL', name='built_to_named'),
        Index('idx_artifact_versions_worklog_id', 'worklog_id'),
        Index('idx_artifact_versions_built_to', 'built_to_artifact_id', 'built_to_version'),
    )

    def __repr__(self) -> str:
        return f'ArtifactVersion(artifact_id={self.artifact_id!r}, version={self.version!r})'


class ArtifactContent(Base):
    """The bytes of one artifact version, apart from its row so a list of versions never reads them."""

    __tablename__ = 'artifact_contents'
    artifact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ['artifact_id', 'version'],
            ['artifact_versions.artifact_id', 'artifact_versions.version'],
            ondelete='CASCADE',
            name='fk_artifact_contents_version',
        ),
        {'info': {RECORDED: False}},
    )

    def __repr__(self) -> str:
        return f'ArtifactContent(artifact_id={self.artifact_id!r}, version={self.version!r})'
