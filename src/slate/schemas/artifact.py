"""An artifact's read, the summary a record's read lists, and the answer to a write. No answer carries an artifact's bytes."""

import datetime as dt

from slate.schemas.record import RecordModel
from slate.schemas.record import RecordSummary
from slate.schemas.write_effects import Written


class ArtifactVersionSummary(RecordModel):
    """One version: its type, size and digest, what it was built to, and who wrote it from where.

    `content_digest` is `sha256:<hex>` over the stored bytes, which the content read answers as its
    ETag. `built_to` is the address of the version it was built to, as `6649/home-page@2`, and null
    where it names none. Once that version's record is deleted, it is the address the write named.
    """

    version: int
    content_type: str
    byte_count: int
    content_digest: str
    built_to: str | None = None
    written_by: str
    session: str | None = None
    worklog: str | None = None
    written_ts: dt.datetime
    flow_id: str | None = None


class ArtifactSummary(RecordModel):
    """An artifact as a record's read lists it: its name and its newest version."""

    record_number: int
    name: str
    address: str
    created_ts: dt.datetime
    latest: ArtifactVersionSummary


class ListedArtifact(ArtifactSummary):
    """An artifact as `GET /artifacts` lists it, naming its record, so a list across an initiative's issues groups by record."""

    record: RecordSummary


class Artifact(RecordModel):
    """An artifact with every version, oldest first. The last is the newest, which a read with no version gets."""

    record: RecordSummary
    name: str
    address: str
    created_ts: dt.datetime
    versions: list[ArtifactVersionSummary]


class ArtifactWritten(Written):
    """The artifact after the write. Its newest version is the one written, or the unchanged one a repeat write found."""

    artifact: Artifact
