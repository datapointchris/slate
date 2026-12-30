"""The cost rates in force, and a push that sets each row it names. `models/cost_rate.py` says what a row holds.

A push takes one transaction-scoped advisory lock before it reads the rows in force, so two pushes
apply one after the other. A row counting under half the events behind the held one keeps the held
rate and warns, because a warehouse rebuild can leave a day's read with a handful of rows. A row
whose values match the held one writes nothing, so a push of the same numbers again changes
nothing and warns. Every row the push leaves out stays.
"""

from __future__ import annotations

from collections.abc import Sequence

import structlog
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

logger = structlog.get_logger()

COST_RATES_LOCK = 'slate.cost_rates'
# A row counting fewer events than this share of the held row's keeps the held rate.
THIN_SHARE = 0.5


def run_kind_name(run_kind: str | None) -> str:
    if run_kind is None:
        return 'every run kind'
    return "a person's session" if run_kind == '' else f'run kind {run_kind}'


def rates_in_force(session: Session) -> Sequence[models.CostRate]:
    """Every row, by event and then run kind, the rate across every run kind first."""
    return session.scalars(select(models.CostRate).order_by(models.CostRate.event, models.CostRate.run_kind.asc().nulls_first())).all()


def rate_view(row: models.CostRate) -> schemas.CostRate:
    return schemas.CostRate(
        event=row.event,
        run_kind=row.run_kind,
        window_start_ts=row.window_start_ts,
        window_end_ts=row.window_end_ts,
        count=row.count,
        p50=dict(row.p50),
        p90=dict(row.p90),
        pushed_ts=row.pushed_ts,
        pushed_by=row.pushed_by,
    )


def cost_rates_view(session: Session) -> schemas.CostRates:
    return schemas.CostRates(rates=[rate_view(row) for row in rates_in_force(session)])


def set_cost_rates(session: Session, body: schemas.CostRatesSet, pushed_by: str, effects: WriteEffects) -> None:
    """Set each row the push names, keeping a thin row's held rate and every row it leaves out."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(COST_RATES_LOCK))))
    held = {(row.event, row.run_kind): row for row in rates_in_force(session)}
    written = kept = 0
    for rate in body.rates:
        row = held.get((rate.event, rate.run_kind))
        if row is not None and rate.count < row.count * THIN_SHARE:
            effects.warn(
                WriteEffectCode.COST_RATE_KEPT,
                f'The {rate.event} rate for {run_kind_name(rate.run_kind)} counted {rate.count} events, under half the {row.count} '
                f'behind the rate pushed {effects.moment(row.pushed_ts)}, so that rate stays.',
            )
            kept += 1
            continue
        values = {
            'window_start_ts': rate.window_start_ts,
            'window_end_ts': rate.window_end_ts,
            'count': rate.count,
            'p50': dict(rate.p50),
            'p90': dict(rate.p90),
        }
        if row is None:
            session.add(models.CostRate(event=rate.event, run_kind=rate.run_kind, pushed_by=pushed_by, **values))
        elif any(getattr(row, column) != value for column, value in values.items()):
            for column, value in values.items():
                setattr(row, column, value)
            row.pushed_by, row.pushed_ts = pushed_by, func.now()
        else:
            continue
        written += 1
    if not written and not kept:
        effects.warn(WriteEffectCode.COST_RATES_UNCHANGED, 'The push matched every rate in force, so nothing changed.')
    session.flush()
    logger.info('cost_rates_set', rates=len(body.rates), written=written)
