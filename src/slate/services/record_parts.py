"""Read what every kind's read carries beside its own fields, so each kind fills it the same way.

The parts of several records read together, one query per part for all of them, as a batch read reads them.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.services.artifact_views import records_artifacts
from slate.services.claim_views import claim_histories
from slate.services.comment_views import records_comments
from slate.services.document_views import records_documents
from slate.services.read_derivations import Derivation
from slate.services.record_lookup import redirect_sentence


def records_parts(session: Session, numbers: Iterable[int], now: dt.datetime) -> dict[int, schemas.RecordParts]:
    """Each record's parts, every record's claims, comments, documents, artifacts and redirects read in one query each."""
    distinct = list(dict.fromkeys(numbers))
    claims = claim_histories(session, distinct, now)
    comments = records_comments(session, distinct)
    documents = records_documents(session, distinct)
    artifacts = records_artifacts(session, distinct)
    redirects = redirected_to(session, distinct)
    return {
        number: schemas.RecordParts(
            claims=claims.get(number, []),
            comments=comments.get(number, []),
            documents=documents.get(number, []),
            artifacts=artifacts.get(number, []),
            redirected_from=redirects.get(number, []),
        )
        for number in distinct
    }


def records_parts_if(needed: Collection[Derivation], session: Session, numbers: Iterable[int]) -> dict[int, schemas.RecordParts]:
    """Each record's parts read now, where `needed` holds them, else none of them."""
    if Derivation.PARTS in needed:
        return records_parts(session, numbers, dt.datetime.now(dt.UTC))
    return {number: schemas.RecordParts() for number in numbers}


def record_parts_if(needed: Collection[Derivation], session: Session, number: int) -> schemas.RecordParts:
    """The record's parts read now, where `needed` holds them, else none of them."""
    return records_parts_if(needed, session, [number])[number]


def redirected_to(session: Session, numbers: list[int]) -> dict[int, list[schemas.RedirectedFrom]]:
    """Each retired number leading to each of `numbers`, oldest first, with the sentence a refusal through it gives."""
    query = select(models.RecordRedirect).where(models.RecordRedirect.to_number.in_(numbers))
    redirects = session.scalars(query.order_by(models.RecordRedirect.redirected_ts, models.RecordRedirect.number)).all()
    if not redirects:
        return {}
    kinds = dict(session.execute(select(models.Record.number, models.Record.kind).where(models.Record.number.in_(numbers))).all())
    by_target: dict[int, list[schemas.RedirectedFrom]] = {}
    for redirect in redirects:
        by_target.setdefault(redirect.to_number, []).append(
            schemas.RedirectedFrom(
                number=redirect.number,
                reason=redirect.reason,
                former_kind=redirect.former_kind,
                former_title=redirect.former_title,
                redirected_ts=redirect.redirected_ts,
                sentence=redirect_sentence(session, redirect, kinds.get(redirect.to_number, '')),
            )
        )
    return by_target
