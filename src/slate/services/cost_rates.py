"""The cost rates in force, and a push that sets each row it names. `models/cost_rate.py` says what a row holds.

A push takes one transaction-scoped advisory lock before it reads the rows in force, so two pushes
apply one after the other. Two guards keep a held rate and warn:

- A row measured over a window that ends before the held row's is stale, as a retried older push is.
- A row counting under half the held row's events per day of window is thin, because a warehouse
  rebuild can leave a day's read with a handful of rows. Once its window ends a whole held window
  after the held one's end, the held rate is that old, so the thin row replaces it.

A row whose values match the held one writes nothing, so a push of the same numbers again changes
nothing and warns. Every row the push leaves out stays. A `replace` push sets exactly the rows it
names, past both guards, and removes every other, so a person corrects a wrong rate with one.
"""

from __future__ import annotations

import datetime as dt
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
# A row counting fewer events per day of window than this share of the held row's keeps the held rate.
THIN_SHARE = 0.5
ONE_DAY = dt.timedelta(days=1)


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


def per_day(count: int, start: dt.datetime, end: dt.datetime) -> float:
    return count / ((end - start) / ONE_DAY)


def held_reason(rate: schemas.CostRateSet, row: models.CostRate, effects: WriteEffects) -> tuple[WriteEffectCode, str] | None:
    """Why the held `row` stays against `rate`, as the warning that says so, or None where `rate` replaces it."""
    name = f'The {rate.event} rate for {run_kind_name(rate.run_kind)}'
    if rate.window_end_ts < row.window_end_ts:
        return WriteEffectCode.COST_RATE_STALE, (
            f'{name} was measured to {effects.moment(rate.window_end_ts)}, before the window of the rate in force ends at '
            f'{effects.moment(row.window_end_ts)}, so that rate stays.'
        )
    pushed = per_day(rate.count, rate.window_start_ts, rate.window_end_ts)
    held = per_day(row.count, row.window_start_ts, row.window_end_ts)
    replaced_by = row.window_end_ts + (row.window_end_ts - row.window_start_ts)
    if pushed < held * THIN_SHARE and rate.window_end_ts < replaced_by:
        return WriteEffectCode.COST_RATE_KEPT, (
            f'{name} counted {pushed:.3g} events a day, under half the {held:.3g} behind the rate pushed '
            f'{effects.moment(row.pushed_ts)}, so that rate stays until a window ending after {effects.moment(replaced_by)} replaces it.'
        )
    return None


def set_cost_rates(session: Session, body: schemas.CostRatesSet, pushed_by: str, effects: WriteEffects) -> None:
    """Set each row the push names, keeping a stale or thin row's held rate and every row it leaves out, unless it replaces them."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(COST_RATES_LOCK))))
    held = {(row.event, row.run_kind): row for row in rates_in_force(session)}
    written = kept = removed = 0
    for rate in body.rates:
        row = held.get((rate.event, rate.run_kind))
        if row is not None and not body.replace and (reason := held_reason(rate, row, effects)) is not None:
            effects.warn(*reason)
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
    if body.replace:
        named = {(rate.event, rate.run_kind) for rate in body.rates}
        for key, row in held.items():
            if key not in named:
                session.delete(row)
                effects.did(WriteEffectCode.COST_RATE_REMOVED, f'Removed the {row.event} rate for {run_kind_name(row.run_kind)}.')
                removed += 1
    if not written and not kept and not removed:
        effects.warn(WriteEffectCode.COST_RATES_UNCHANGED, 'The push matched every rate in force, so nothing changed.')
    session.flush()
    logger.info('cost_rates_set', rates=len(body.rates), written=written, kept=kept, removed=removed, replace=body.replace)
