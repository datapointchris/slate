"""The set of constants every estimate draws its reference class with, each set fitted before it, and the fit that writes one.

`services/estimate_fit.py` says how a fit scores a set, and `docs/weights.md` why.
"""

import datetime as dt
import time

from fastapi import APIRouter
from fastapi import status

from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.read_declarations import versioned
from slate.services.estimate_fit import fit
from slate.services.estimate_fit import params_history
from slate.services.estimate_fit import params_read
from slate.services.estimate_fit import report_fit
from slate.services.estimates import newest_params
from slate.services.row_limit import RowLimit
from slate.services.write_effects import Effects

router = APIRouter()


@router.get('', response_model=schemas.EstimateParamsRead, status_code=status.HTTP_200_OK)
@versioned()
def read_in_force(session: DbSession) -> schemas.EstimateParamsRead:
    """The newest fitted set, or the code's constants where none was fitted, with every field about a fit null."""
    return params_read(newest_params(session))


@router.get('/history', response_model=list[schemas.EstimateParamsRead], status_code=status.HTTP_200_OK)
@versioned()
def read_history(session: DbSession, limit: RowLimit = None) -> list[schemas.EstimateParamsRead]:
    """Every fitted set, the newest first. The code's constants are no row, so they are never listed."""
    return [params_read(row) for row in params_history(session, limit)]


@router.post('/fit', response_model=schemas.EstimateParamsFitted, status_code=status.HTTP_200_OK)
def fit_(session: DbSession, caller: CurrentCaller, effects: Effects) -> schemas.EstimateParamsFitted:
    """Fit the constants by a walk-forward backtest over the issues completed in the last 90 days, and put the best set in force.

    The search starts from the set in force, so the new set scores no worse over those issues. The
    answer gives the new set's score, and `previous` the set it replaced, whose score over the same
    issues the new set carries. Where no issue can be scored, it writes nothing and warns
    `estimate_params_unscored`. A search that stops before it converges, at its deadline or its
    last round, warns `estimate_fit_cut_short`. A person runs this route, which no service scope
    reaches. The upkeep runner's finish fits weekly under `slate.upkeep.run`.
    """
    began = time.monotonic()
    previous = newest_params(session)
    fitted = fit(session, caller_actor(caller), dt.datetime.now(dt.UTC), began)
    session.commit()
    report_fit(fitted, effects)
    in_force = fitted.row if fitted.row is not None else previous
    return effects.answer(schemas.EstimateParamsFitted, estimate_params=params_read(in_force), previous=params_read(previous))
