"""The weights in force, setting a weights file as a new row, and every row applied before it.

A set parses the file's text as YAML, checks it against `WeightsFile`, and stores the sha256 of its
UTF-8 bytes. A file whose digest matches the row in force changes nothing and warns, so a caller
retrying its PUT writes no second row. Each set takes one transaction-scoped advisory lock before
it reads the row in force, so two PUTs of one file at once still write one row. Every earlier row
stays. `models/weights.py` says what a row
holds.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

import structlog
import yaml
from fastapi import HTTPException
from fastapi import status
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.services.cost_amounts import COUNTED_KINDS
from slate.services.row_limit import apply_row_limit
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

logger = structlog.get_logger()

WEIGHTS_LOCK = 'slate.weights'
DEFAULT_UNIT = 'units'
DEFAULT_BASIS = 'slate defaults: no weights file applied, so each unit counts once'


@dataclass(frozen=True)
class WeightsInForce:
    """The weights a score or an estimate counts in: the newest row, or slate's defaults where `row` is None."""

    row: models.AppliedWeights | None
    unit: str
    basis: str
    kinds: dict[str, float]
    score: schemas.ScoreWeights

    @property
    def id(self) -> int | None:
        return None if self.row is None else self.row.id


DEFAULTS = WeightsInForce(None, DEFAULT_UNIT, DEFAULT_BASIS, {DEFAULT_UNIT: 1.0}, schemas.ScoreWeights())


def newest_row(session: Session) -> models.AppliedWeights | None:
    return session.scalars(select(models.AppliedWeights).order_by(models.AppliedWeights.id.desc()).limit(1)).first()


def in_force(row: models.AppliedWeights | None) -> WeightsInForce:
    if row is None:
        return DEFAULTS
    return WeightsInForce(row, row.unit, row.basis, dict(row.kinds), schemas.ScoreWeights.model_validate(row.score))


def weights_in_force(session: Session) -> WeightsInForce:
    return in_force(newest_row(session))


def weights_view(weights: WeightsInForce) -> schemas.Weights:
    row = weights.row
    return schemas.Weights(
        id=weights.id,
        defaults=row is None,
        applied_ts=None if row is None else row.applied_ts,
        applied_by=None if row is None else row.applied_by,
        digest=None if row is None else row.digest,
        unit=weights.unit,
        basis=weights.basis,
        kinds=weights.kinds,
        score=weights.score,
    )


# Each distinct kind reported, one index probe per kind, since a deployment reports few kinds over many rows.
KINDS_REPORTED = text("""
WITH RECURSIVE reported AS (
    (SELECT kind FROM cost_amounts ORDER BY kind LIMIT 1)
    UNION ALL
    SELECT (SELECT kind FROM cost_amounts WHERE kind > reported.kind ORDER BY kind LIMIT 1) FROM reported WHERE reported.kind IS NOT NULL
)
SELECT kind FROM reported WHERE kind IS NOT NULL
""")


def undeclared_kinds(session: Session, weights: WeightsInForce) -> list[schemas.UndeclaredKind]:
    """Each kind some session reported that the weights leave out, so it counts at weight 0, with its amount in all, by name.

    A counted kind is never a cost, so it is left out.
    """
    undeclared = [kind for kind in session.scalars(KINDS_REPORTED) if kind not in weights.kinds and kind not in COUNTED_KINDS]
    if not undeclared:
        return []
    query = (
        select(models.SpanHourAmount.kind, func.sum(models.SpanHourAmount.amount))
        .where(models.SpanHourAmount.kind.in_(undeclared))
        .group_by(models.SpanHourAmount.kind)
        .order_by(models.SpanHourAmount.kind)
    )
    return [schemas.UndeclaredKind(kind=kind, amount=amount) for kind, amount in session.execute(query)]


def weights_in_force_view(session: Session, weights: WeightsInForce) -> schemas.WeightsInForce:
    """The weights as `weights_view` gives them, with each kind reported that they leave at weight 0."""
    return schemas.WeightsInForce(**weights_view(weights).model_dump(), undeclared_kinds=undeclared_kinds(session, weights))


def weights_history(session: Session, limit: int | None) -> Sequence[models.AppliedWeights]:
    """Every applied row, the newest first."""
    return session.scalars(apply_row_limit(select(models.AppliedWeights).order_by(models.AppliedWeights.id.desc()), limit)).all()


def refused(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def parsed_file(text: str) -> schemas.WeightsFile:
    """The file's text as a `WeightsFile`, refusing YAML that does not parse or does not match the schema."""
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise refused(f'The weights file is not YAML: {error}') from None
    try:
        return schemas.WeightsFile.model_validate(loaded)
    except ValidationError as error:
        problems = '; '.join(f'{".".join(str(part) for part in issue["loc"]) or "the file"}: {issue["msg"]}' for issue in error.errors())
        raise refused(f'The weights file does not match `slate weights schema`: {problems}') from None


def file_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def set_weights(session: Session, body: schemas.WeightsSet, applied_by: str, effects: WriteEffects) -> WeightsInForce:
    """Apply the file as the row in force, keeping every earlier one. A file already in force writes nothing."""
    file = parsed_file(body.file)
    digest = file_digest(body.file)
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(WEIGHTS_LOCK))))
    current = newest_row(session)
    if current is not None and current.digest == digest:
        effects.warn(
            WriteEffectCode.WEIGHTS_UNCHANGED, f'Weights {current.id}, applied {effects.moment(current.applied_ts)}, hold this file.'
        )
        return in_force(current)
    row = models.AppliedWeights(
        applied_by=applied_by,
        digest=digest,
        file=body.file,
        unit=file.cost.unit,
        basis=file.cost.basis,
        kinds=file.cost.kinds,
        score=file.score.model_dump(),
    )
    session.add(row)
    session.flush()
    if current is not None:
        effects.did(WriteEffectCode.WEIGHTS_REPLACED, f'Weights {current.id} stay as history; {row.id} is in force.')
    if (previous := in_force(current).unit) != row.unit:
        effects.warn(
            WriteEffectCode.COST_UNIT_CHANGED,
            f'The cost unit moved from {previous!r} to {row.unit!r}. Each benefit judged in {previous!r} leaves its '
            f'record unscored until it is judged again in {row.unit!r}.',
        )
    logger.info('weights_set', weights=row.id, digest=digest, unit=row.unit, kinds=sorted(row.kinds))
    return in_force(row)
