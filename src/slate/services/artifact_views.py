"""Read artifacts back without their bytes: each version with who wrote it, and the address of the version it was built to."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Sequence

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import case
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from slate import models
from slate import schemas
from slate.api.exceptions import with_article
from slate.models.record import Kind
from slate.services.record_summaries import record_summaries
from slate.services.row_limit import apply_row_limit
from slate.services.worklog_names import worklog_names

ARTIFACT_LOAD_OPTIONS = (selectinload(models.Artifact.versions),)


def built_to_addresses(session: Session, versions: Iterable[models.ArtifactVersion]) -> dict[int, str]:
    """The address of each artifact that a version was built to, by the artifact's id."""
    ids = {version.built_to_artifact_id for version in versions if version.built_to_artifact_id is not None}
    if not ids:
        return {}
    rows = session.execute(
        select(models.Artifact.id, models.Artifact.record_number, models.Artifact.name).where(models.Artifact.id.in_(ids))
    )
    return {id_: f'{number}/{name}' for id_, number, name in rows}


def built_to(version: models.ArtifactVersion, sources: dict[int, str]) -> str | None:
    """Where the version it was built to lives now, after any fold, or the address it was written with once that is deleted."""
    if version.built_to_artifact_id in sources:
        return f'{sources[version.built_to_artifact_id]}@{version.built_to_version}'
    return version.built_to_address


def version_summaries(session: Session, versions: Sequence[models.ArtifactVersion]) -> list[schemas.ArtifactVersionSummary]:
    """Each version's summary, every worklog's name and built-to address read once for all of them."""
    worklogs = worklog_names(session, (version.worklog_id for version in versions))
    sources = built_to_addresses(session, versions)
    return [
        schemas.ArtifactVersionSummary(
            version=version.version,
            content_type=version.content_type,
            byte_count=version.byte_count,
            content_digest=version.content_digest,
            built_to=built_to(version, sources),
            written_by=version.written_by,
            session=version.session_id,
            worklog=worklogs.get(version.worklog_id) if version.worklog_id is not None else None,
            written_ts=version.written_ts,
            flow_id=version.flow_id,
        )
        for version in versions
    ]


def artifact_view(session: Session, artifact: models.Artifact) -> schemas.Artifact:
    return schemas.Artifact(
        record=record_summaries(session, [artifact.record_number])[artifact.record_number],
        name=artifact.name,
        address=artifact.address,
        created_ts=artifact.created_ts,
        versions=version_summaries(session, artifact.versions),
    )


def artifact_summaries(session: Session, artifacts: Sequence[models.Artifact]) -> list[schemas.ArtifactSummary]:
    """Each artifact with its newest version. Each needs its versions loaded."""
    newest = version_summaries(session, [artifact.versions[-1] for artifact in artifacts])
    return [
        schemas.ArtifactSummary(
            record_number=artifact.record_number,
            name=artifact.name,
            address=artifact.address,
            created_ts=artifact.created_ts,
            latest=latest,
        )
        for artifact, latest in zip(artifacts, newest, strict=True)
    ]


def issue_numbers_of(session: Session, initiative: int) -> list[int]:
    query = (
        select(models.Issue.number)
        .join(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
        .where(models.Initiative.number == initiative)
    )
    return list(session.scalars(query))


def list_artifacts(session: Session, record: models.Record, with_issues: bool, limit: int | None) -> list[schemas.ListedArtifact]:
    """The record's artifacts, then each of its issues' where `with_issues` asks, each with its newest version.

    The record's own come first, then each issue's by its number, each record's by name. Only an
    initiative holds issues, so `with_issues` on any other kind answers 422.
    """
    numbers = [record.number]
    if with_issues:
        if record.kind != Kind.INITIATIVE:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f'#{record.number} is {with_article(record.kind)}, and only an initiative holds issues',
            )
        numbers.extend(issue_numbers_of(session, record.number))
    query = (
        select(models.Artifact)
        .options(*ARTIFACT_LOAD_OPTIONS)
        .where(models.Artifact.record_number.in_(numbers))
        .order_by(case((models.Artifact.record_number == record.number, 0), else_=1), models.Artifact.record_number, models.Artifact.name)
    )
    artifacts = session.scalars(apply_row_limit(query, limit)).all()
    named = record_summaries(session, (artifact.record_number for artifact in artifacts))
    return [
        schemas.ListedArtifact(**dict(summary), record=named[summary.record_number]) for summary in artifact_summaries(session, artifacts)
    ]


def records_artifacts(session: Session, numbers: Iterable[int]) -> dict[int, list[schemas.ArtifactSummary]]:
    """Each record's artifacts in the order they were started, read together."""
    query = (
        select(models.Artifact)
        .options(*ARTIFACT_LOAD_OPTIONS)
        .where(models.Artifact.record_number.in_(list(numbers)))
        .order_by(models.Artifact.created_ts, models.Artifact.id)
    )
    artifacts = session.scalars(query).all()
    by_record: dict[int, list[schemas.ArtifactSummary]] = defaultdict(list)
    for artifact, summary in zip(artifacts, artifact_summaries(session, artifacts), strict=True):
        by_record[artifact.record_number].append(summary)
    return dict(by_record)
