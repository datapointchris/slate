"""The cost rates in force, and the push that sets them. `docs/weights.md` says how a price reads them."""

from fastapi import APIRouter
from fastapi import status

from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.read_declarations import versioned
from slate.services.cost_rates import cost_rates_view
from slate.services.cost_rates import set_cost_rates
from slate.services.write_effects import Effects

router = APIRouter()


@router.get('', response_model=schemas.CostRates, status_code=status.HTTP_200_OK)
@versioned()
def read_in_force(session: DbSession) -> schemas.CostRates:
    """Every rate in force, by event and then run kind, the rate across every run kind first. Empty before any push."""
    return cost_rates_view(session)


@router.put('', response_model=schemas.CostRatesWritten, status_code=status.HTTP_200_OK)
def set_(body: schemas.CostRatesSet, session: DbSession, caller: CurrentCaller, effects: Effects) -> schemas.CostRatesWritten:
    """Set each rate the push names, keeping every rate it leaves out unless `replace` is set.

    A rate measured over a window ending before the held one's keeps the held rate and warns `cost_rate_stale`. A
    rate counting under half the held one's events a day keeps the held rate and warns `cost_rate_kept`. That guard
    yields once the rate's window ends a whole held window after the held one's. A push changing no rate warns
    `cost_rates_unchanged`.

    `replace` sets exactly the rates the push names, past both guards. It removes each other rate in force and
    reports `cost_rate_removed` for each.
    """
    set_cost_rates(session, body, caller_actor(caller), effects)
    session.commit()
    return effects.answer(schemas.CostRatesWritten, cost_rates=cost_rates_view(session))
