"""Judging what having a record done is worth per week, and why. `services/record_scores.py` reads the judgment.

Any issue, initiative or idea takes one, open or not, so a judgment written before a close stays
readable after it. A pursuit is a direction rather than work, so it takes none.
"""

from __future__ import annotations

from fastapi import HTTPException
from fastapi import status

from slate import models
from slate import schemas
from slate.models.record import Kind
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects


def judge(record: models.Record, body: schemas.BenefitJudgment, unit: str, effects: WriteEffects) -> None:
    """Set the record's benefit, its reason, and the cost unit in force, noting where it replaces an earlier judgment."""
    if record.kind == Kind.PURSUIT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f'#{record.number} is a pursuit, which is a direction rather than work, so it takes no benefit.',
        )
    judged = (body.benefit_per_week, body.benefit_reason, unit)
    if record.benefit_per_week is not None and (record.benefit_per_week, record.benefit_reason, record.benefit_unit) != judged:
        effects.did(
            WriteEffectCode.BENEFIT_REJUDGED,
            f'#{record.number} was judged {record.benefit_per_week:g} {record.benefit_unit} per week: {record.benefit_reason}',
            record.number,
        )
    record.benefit_per_week, record.benefit_reason, record.benefit_unit = judged
