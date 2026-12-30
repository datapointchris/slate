"""Artifacts on any record: files of any type written a version at a time, read as JSON without their bytes.

Each version's bytes are read on a route of their own.

An artifact is addressed by its record and its name, as `/artifacts/6649/home-page`. A write is a
PUT of the raw bytes, under the Content-Type its reads answer with, the way an object store takes a
PUT. A version's bytes never change, so the content route tags each answer with the version's
digest, answers 304 to a reader that already holds it, and lets the reader's own cache keep it for
good. The answer is `private`, because only a token's bearer may read it.
"""

import datetime as dt
from dataclasses import dataclass
from typing import Annotated
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status

from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.claimed_records import require_claimed_record
from slate.api.client_scopes import ARTIFACT_WRITE
from slate.api.read_declarations import answers_untagged
from slate.api.read_declarations import versioned
from slate.models.document import DOCUMENT_NAME_PATTERN
from slate.services.artifact_views import artifact_view
from slate.services.artifact_views import list_artifacts
from slate.services.artifacts import ARTIFACT_MAX_BYTES
from slate.services.artifacts import ArtifactWrite
from slate.services.artifacts import resolve_artifact
from slate.services.artifacts import resolve_artifact_version
from slate.services.artifacts import version_content
from slate.services.artifacts import write_artifact_version
from slate.services.record_lookup import resolve_record
from slate.services.row_limit import RowLimit
from slate.services.write_effects import Effects
from slate.tracing.named_work import name_agent_session
from slate.tracing.named_work import name_record

router = APIRouter()

ArtifactName = Annotated[str, Path(pattern=DOCUMENT_NAME_PATTERN, description='Lowercase words joined by hyphens, unique on its record')]

# A version's bytes never change, so a reader keeps them for good. Only the bearer of a token reads them.
# `no-transform` keeps an edge such as Cloudflare from compressing them, which weakens the tag, or rewriting HTML.
IMMUTABLE = 'private, max-age=31536000, immutable, no-transform'

BINARY = {'schema': {'type': 'string', 'format': 'binary'}}


@dataclass(frozen=True)
class ArtifactBody:
    content: bytes
    content_type: str | None


def refused_past_the_cap(sent: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f'an artifact version holds at most {ARTIFACT_MAX_BYTES} bytes ({ARTIFACT_MAX_BYTES // 2**20} MiB), and this body {sent}',
    )


async def artifact_body(request: Request) -> ArtifactBody:
    """The write's raw body, read here so the handler never awaits, and refused with 413 once it passes the cap.

    A declared Content-Length past the cap is refused before a byte is read. Otherwise the stream is
    read until it ends or passes the cap, so a body sent with no length, or a wrong one, holds at
    most the cap and one chunk.
    """
    declared = request.headers.get('content-length')
    if declared is not None and declared.isdigit() and int(declared) > ARTIFACT_MAX_BYTES:
        raise refused_past_the_cap(f'declares {int(declared)}')
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > ARTIFACT_MAX_BYTES:
            raise refused_past_the_cap('passes it')
    return ArtifactBody(bytes(content), request.headers.get('content-type'))


RawArtifactBody = Annotated[ArtifactBody, Depends(artifact_body)]

WRITE_BODY: dict[str, Any] = {
    'requestBody': {
        'required': True,
        'description': "The version's bytes, sent under the Content-Type that its content read answers with, such as image/png",
        'content': {'application/octet-stream': BINARY},
    }
}


@router.put('/{record}/{name}', response_model=schemas.ArtifactWritten, status_code=status.HTTP_200_OK, openapi_extra=WRITE_BODY)
def write(
    record: str,
    name: ArtifactName,
    body: RawArtifactBody,
    response: Response,
    session: DbSession,
    caller: CurrentCaller,
    effects: Effects,
    built_to: Annotated[
        str | None, Query(description='The version this one was built to, as <record>/<name>@<version>, the newest where it names none')
    ] = None,
    agent_session: Annotated[str | None, Query(alias='session', min_length=1, description='The agent session writing it')] = None,
    host: Annotated[str | None, Query(description='The host the session runs on')] = None,
):
    """Write the artifact's next version from the raw body, creating the artifact with 201 on its first.

    The version names the caller, the agent session writing it, and the worklog that session is in.
    The API computes its digest over the bytes it stores. A body past `ARTIFACT_MAX_BYTES` answers
    413 naming the cap, and an empty one or a missing Content-Type answers 422. A `built_to` that
    names nothing answers 422. Bytes, type and `built_to` all matching the newest version's write
    nothing and warn. A client reaching it through a claimed-record scope alone writes only on a
    record whose live claim `session` holds, or 403.
    """
    number = resolve_record(session, record).number
    name_record(number)
    name_agent_session(agent_session)
    now = dt.datetime.now(dt.UTC)
    require_claimed_record(session, caller, ARTIFACT_WRITE, number, agent_session, now)
    request = ArtifactWrite(body.content, body.content_type, built_to, agent_session, host)
    artifact, created = write_artifact_version(session, number, name, request, caller_actor(caller), now, effects)
    session.commit()
    if created:
        response.status_code = status.HTTP_201_CREATED
    return effects.answer(schemas.ArtifactWritten, artifact=artifact_view(session, artifact))


@router.get('', response_model=list[schemas.ListedArtifact], status_code=status.HTTP_200_OK)
@versioned()
def read_many(
    session: DbSession,
    record: Annotated[str, Query(description='The record whose artifacts to list, by number')],
    with_issues: Annotated[bool, Query(description="With an initiative, its issues' artifacts too")] = False,
    limit: RowLimit = None,
):
    """Each artifact on the record, with its newest version, and on each of an initiative's issues where `with_issues` asks.

    The record's own come first, then each issue's by its number, each record's by name.
    """
    held = resolve_record(session, record)
    name_record(held.number)
    return list_artifacts(session, held, with_issues, limit)


@router.get('/{record}/{name}', response_model=schemas.Artifact, status_code=status.HTTP_200_OK)
@versioned()
def read(record: str, name: ArtifactName, session: DbSession):
    """The artifact and every version, oldest first, without their bytes.

    Through a number a fold retired, it answers the artifact that number held as `name`, wherever
    later folds moved it, and the target's own `<name>` where the number held none.
    """
    artifact = resolve_artifact(session, record, name)
    name_record(artifact.record_number)
    return artifact_view(session, artifact)


CONTENT_ANSWERS: dict[int | str, dict[str, Any]] = {
    status.HTTP_200_OK: {
        'description': (
            "The version's bytes under the media type it was written with. Its ETag is the version's content_digest,"
            ' quoted, and it never changes'
        ),
        'content': {'application/octet-stream': BINARY},
    },
    status.HTTP_304_NOT_MODIFIED: {'description': "If-None-Match named the version's digest, so the reader already holds its bytes"},
}


@router.get('/{record}/{name}/versions/{version}/content', response_class=Response, responses=CONTENT_ANSWERS)
@answers_untagged(because="a version's bytes never change, so its digest tags the answer, which a trail mark would only weaken")
def read_content(
    record: str,
    name: ArtifactName,
    version: Annotated[int, Path(ge=1, description='The version whose bytes to read')],
    request: Request,
    session: DbSession,
) -> Response:
    """One version's bytes, under the media type it was written with, tagged with its digest.

    A request whose If-None-Match names the digest answers 304 without reading the bytes.
    """
    artifact = resolve_artifact(session, record, name)
    name_record(artifact.record_number)
    held = resolve_artifact_version(artifact, version)
    tag = f'"{held.content_digest}"'
    headers = {'ETag': tag, 'Cache-Control': IMMUTABLE, 'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': 'sandbox'}
    if names_tag(request.headers.get('if-none-match'), tag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(version_content(session, held), media_type=held.content_type, headers=headers)


def names_tag(if_none_match: str | None, tag: str) -> bool:
    """Whether If-None-Match names `tag` or `*`, compared weakly as RFC 9110 § 13.1.2 compares it."""
    if not if_none_match:
        return False
    named = {part.strip().removeprefix('W/') for part in if_none_match.split(',')}
    return '*' in named or tag in named
