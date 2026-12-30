"""Write an artifact's next version, find an artifact or one of its versions by address, and read a version's bytes.

An artifact is addressed as `<record>/<name>`, and one version of it as `<record>/<name>@<version>`.
`parse_artifact_address` is the one reader of that form. A version written in a session names the
worklog the session is in, as a document version does.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass

import structlog
from fastapi import HTTPException
from fastapi import status
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate.api.exceptions import NotFoundException
from slate.models.document import DOCUMENT_NAME_PATTERN
from slate.services.documents import session_worklog
from slate.services.record_lookup import redirect_named
from slate.services.record_lookup import resolve_record
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

logger = structlog.get_logger()

# The most bytes one version holds. A body past it is refused before any row is written. The API
# holds a body whole while it writes it, so the cap bounds what one write adds to the pod's memory.
ARTIFACT_MAX_BYTES = 8 * 1024 * 1024

ADDRESS = re.compile(rf'^(?P<record>[1-9][0-9]*)/(?P<name>{DOCUMENT_NAME_PATTERN[1:-1]})(?:@(?P<version>[1-9][0-9]*))?$')

# A media type's essence, as RFC 9110 § 8.3.1 spells its type and subtype tokens.
MEDIA_TYPE_ESSENCE = re.compile(r"^[a-z0-9!#$%&'*+.^_`|~-]+/[a-z0-9!#$%&'*+.^_`|~-]+$")


@dataclass(frozen=True)
class ArtifactAddress:
    """An artifact on a record, and one of its versions where the address names one."""

    record: int
    name: str
    version: int | None = None

    def __str__(self) -> str:
        return f'{self.record}/{self.name}' + ('' if self.version is None else f'@{self.version}')


def parse_artifact_address(text: str) -> ArtifactAddress:
    """Read `<record>/<name>` or `<record>/<name>@<version>`, or raise ValueError saying what the form is."""
    matched = ADDRESS.match(text.strip())
    if matched is None:
        raise ValueError(f'{text!r} is no artifact address; one reads <record>/<name> or <record>/<name>@<version>, as 6649/home-page@2')
    version = matched['version']
    return ArtifactAddress(int(matched['record']), matched['name'], None if version is None else int(version))


def version_address(artifact: models.Artifact, version: int) -> str:
    return f'{artifact.address}@{version}'


def content_digest(content: bytes) -> str:
    return f'sha256:{hashlib.sha256(content).hexdigest()}'


def delete_record_artifacts(session: Session, number: int) -> None:
    """Delete the record's artifacts, with every version and its bytes, so the record's own delete can run.

    `artifacts.record_number` refuses that delete while the record holds one, so each path that
    deletes a record runs this first. A version on another record built to one of them keeps the
    address it names, and links to nothing.
    """
    session.execute(delete(models.Artifact).where(models.Artifact.record_number == number))


def stored_content_type(header: str | None) -> str:
    """The media type a write sent as its Content-Type, its essence lowercased, or 422 where it sent none a reader could use."""
    essence, _, parameters = (header or '').partition(';')
    essence = essence.strip().lower()
    if not essence:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="an artifact's write names its media type in Content-Type, as image/png, which its reads answer under",
        )
    if MEDIA_TYPE_ESSENCE.match(essence) is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f'Content-Type {header!r} is no media type')
    kept = '; '.join(part.strip() for part in parameters.split(';') if part.strip())
    return f'{essence}; {kept}' if kept else essence


def find_artifact(session: Session, number: int, name: str) -> models.Artifact | None:
    return session.scalar(select(models.Artifact).where(models.Artifact.record_number == number, models.Artifact.name == name))


def artifact_moved_off(session: Session, retired: int, name: str) -> models.Artifact | None:
    """The artifact that number `retired` held as `name` before a fold moved it, wherever later folds took it."""
    moved = select(models.Artifact).join(models.ArtifactRedirect, models.ArtifactRedirect.artifact_id == models.Artifact.id)
    return session.scalar(moved.where(models.ArtifactRedirect.record_number == retired, models.ArtifactRedirect.name == name))


def resolve_artifact(session: Session, record: str, name: str) -> models.Artifact:
    """The artifact `record` holds as `name`, through a number a fold retired, or 404 naming the artifacts the record holds.

    Through a retired number it answers the artifact that number held as `name`, wherever later
    folds moved it, and the target's own `<name>` where the number held none.
    """
    number = resolve_record(session, record).number
    redirect = redirect_named(session, record)
    moved = artifact_moved_off(session, redirect.number, name) if redirect is not None else None
    artifact = moved or find_artifact(session, number, name)
    if artifact is not None:
        return artifact
    held = session.scalars(select(models.Artifact.name).where(models.Artifact.record_number == number).order_by(models.Artifact.name)).all()
    if held:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f'#{number} has no artifact {name!r}; it holds {", ".join(held)}')
    raise NotFoundException('artifact', f'{number}/{name}', logger)


def resolve_artifact_version(artifact: models.Artifact, version: int) -> models.ArtifactVersion:
    """The version asked for, or 404 naming how many there are."""
    for each in artifact.versions:
        if each.version == version:
            return each
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f'{artifact.address} has {len(artifact.versions)} versions, so there is no version {version}',
    )


def version_content(session: Session, version: models.ArtifactVersion) -> bytes:
    content = session.scalar(
        select(models.ArtifactContent.content).where(
            models.ArtifactContent.artifact_id == version.artifact_id, models.ArtifactContent.version == version.version
        )
    )
    if content is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f'version {version.version} of artifact {version.artifact_id} has no bytes'
        )
    return content


def resolve_built_to(session: Session, address: str) -> models.ArtifactVersion:
    """The version a `built_to` address names, the newest where it names none, or 422 where it names nothing.

    A number a fold retired reads through the address its artifact held there, so a build that
    named its source before the fold still finds it.
    """
    try:
        parsed = parse_artifact_address(address)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f'built_to: {error}') from None
    artifact = find_artifact(session, parsed.record, parsed.name) or artifact_moved_off(session, parsed.record, parsed.name)
    if artifact is None or not artifact.versions:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f'built_to {address} names no artifact')
    if parsed.version is None:
        return artifact.versions[-1]
    for each in artifact.versions:
        if each.version == parsed.version:
            return each
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=f'built_to {address} names no version: {artifact.address} has {len(artifact.versions)}',
    )


def same_version(latest: models.ArtifactVersion, digest: str, content_type: str, built_to: tuple[int | None, int | None]) -> bool:
    held = (latest.content_digest, latest.content_type, (latest.built_to_artifact_id, latest.built_to_version))
    return held == (digest, content_type, built_to)


@dataclass(frozen=True)
class ArtifactWrite:
    """What one write sends: the bytes, the Content-Type they came under, what they were built to, and the session writing them."""

    content: bytes
    content_type: str | None
    built_to: str | None = None
    session: str | None = None
    host: str | None = None


def write_artifact_version(
    session: Session, number: int, name: str, request: ArtifactWrite, written_by: str, now: dt.datetime, effects: WriteEffects
) -> tuple[models.Artifact, bool]:
    """Write the artifact's next version, creating the artifact on its first, and say whether it was created.

    The record's row is locked while the version is counted, so two writes on one record never draw
    the same number or both create the artifact. A write whose bytes, type and `built_to` all match
    the newest version's writes nothing and warns. The same bytes built to another version write
    one, because a reader follows `built_to` to the source a build showed.
    """
    if not request.content:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail='the body is empty; an artifact version holds bytes')
    content_type = stored_content_type(request.content_type)
    session.execute(select(models.Record.number).where(models.Record.number == number).with_for_update(key_share=True))
    built = resolve_built_to(session, request.built_to) if request.built_to is not None else None
    built_to = (built.artifact_id, built.version) if built is not None else (None, None)
    artifact = find_artifact(session, number, name)
    created = artifact is None
    if artifact is None:
        artifact = models.Artifact(record_number=number, name=name, created_ts=now)
        session.add(artifact)
        session.flush()
    digest = content_digest(request.content)
    latest = artifact.versions[-1] if artifact.versions else None
    if latest is not None and same_version(latest, digest, content_type, built_to):
        effects.warn(
            WriteEffectCode.ARTIFACT_UNCHANGED,
            f'Version {latest.version} of {artifact.address} already holds exactly these bytes as {content_type}, '
            'so no version was written.',
            number,
        )
        return artifact, created
    agent_session, worklog = session_worklog(session, request.session, request.host, now)
    version = models.ArtifactVersion(
        artifact=artifact,
        version=(latest.version if latest is not None else 0) + 1,
        content_type=content_type,
        byte_count=len(request.content),
        content_digest=digest,
        built_to_artifact_id=built_to[0],
        built_to_version=built_to[1],
        built_to_address=version_address(built.artifact, built.version) if built is not None else None,
        written_by=written_by,
        session_id=agent_session,
        worklog_id=worklog.id if worklog is not None else None,
        written_ts=now,
    )
    session.add(version)
    session.flush()
    session.add(models.ArtifactContent(artifact_id=artifact.id, version=version.version, content=request.content))
    if agent_session is not None and worklog is None:
        effects.warn(
            WriteEffectCode.NO_WORKLOG,
            f'Session {agent_session} is in no live worklog, so version {version.version} of {artifact.address} names none. '
            f'Hold #{number}, or start or join a worklog on it, so the next version names the go that wrote it.',
            number,
        )
    session.flush()
    logger.info(
        'artifact_version_written',
        artifact=artifact.address,
        version=version.version,
        byte_count=version.byte_count,
        worklog=worklog.name if worklog else None,
    )
    return artifact, created
