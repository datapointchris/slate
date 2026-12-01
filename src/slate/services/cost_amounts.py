"""Sum what sessions spent by kind, and the token counts each read carries beside the amounts.

`cost_moments` holds one row per reported moment, and `cost_amounts` one per moment and kind. A read
narrows the moments to its scope by their session, span and time, and sums each kind over their
amounts. The token kinds among them also go out as `tokens`, so a reader that decodes tokens
reads the counts it read before amounts existed. A sum over no reported moment is None, never zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Mapping

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas

AMOUNT_SUM = func.sum(models.CostAmount.amount).label('amount')
# Joins a query on `cost_moments` to each moment's amounts.
ITS_AMOUNTS = models.CostAmount.key == models.CostMoment.key


def added(parts: Iterable[Mapping[str, float] | None]) -> dict[str, float] | None:
    """Each kind summed over the parts that hold amounts, by kind name, or None when none does."""
    counted = [part for part in parts if part is not None]
    if not counted:
        return None
    total: dict[str, float] = defaultdict(float)
    for part in counted:
        for kind, amount in part.items():
            total[kind] += amount
    return dict(sorted(total.items()))


def amounts_of(rows: Iterable) -> dict[str, float]:
    """Each kind's amount over rows carrying `kind` and `amount`, by kind name."""
    return added([{row.kind: row.amount} for row in rows]) or {}


def tokens_in(amounts: Mapping[str, float]) -> schemas.TokensByKind:
    """The token kinds among the amounts, as whole counts. A kind not spent counts 0."""
    return schemas.TokensByKind(**{kind: round(amounts.get(kind, 0.0)) for kind in schemas.TokensByKind.model_fields})


def tokens_or_none(amounts: Mapping[str, float] | None) -> schemas.TokensByKind | None:
    return None if amounts is None else tokens_in(amounts)


def weighted_cost(amounts: Mapping[str, float], weights: Mapping[str, float]) -> float:
    """The amounts weighed into one cost, kind by kind in name order. A kind the weights leave out counts 0."""
    return sum(weights.get(kind, 0.0) * amounts[kind] for kind in sorted(amounts))


def amounts_by_span(session: Session, span_ids: Iterable[int]) -> dict[int, dict[str, float]]:
    """Each span's amounts by kind, over the moments placed in it. A span with none is left out."""
    ids = list(span_ids)
    if not ids:
        return {}
    query = (
        select(models.CostMoment.span_id, models.CostAmount.kind, AMOUNT_SUM)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(models.CostMoment.span_id.in_(ids))
        .group_by(models.CostMoment.span_id, models.CostAmount.kind)
    )
    by_span: dict[int, list] = defaultdict(list)
    for row in session.execute(query):
        by_span[row.span_id].append(row)
    return {span_id: amounts_of(rows) for span_id, rows in by_span.items()}
