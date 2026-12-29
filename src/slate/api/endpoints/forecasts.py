"""When each lane's open work finishes.

No one noun owns this read. It walks every slot of the order, initiatives and free issues alike,
so it sits at its own path rather than under `/initiatives` or `/issues`.
"""

import datetime as dt
from typing import Annotated

from fastapi import APIRouter
from fastapi import Query
from fastapi import status
from starlette.responses import Response

from slate import schemas
from slate.api.callers import DbSession
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import selects_answer_fields
from slate.api.read_declarations import Clock
from slate.api.read_declarations import versioned
from slate.api.request_zone import RequestZone
from slate.schemas.forecasts import ForecastGrouping
from slate.schemas.forecasts import Lane
from slate.services.forecasts import LANES
from slate.services.forecasts import forecast

router = APIRouter()


@router.get('', response_model=schemas.Forecast, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.Forecast))
@versioned(reads={'span_hour_amounts'}, clocks={Clock.DAY, Clock.HELD_FOR})
def read_forecast(
    session: DbSession,
    zone: RequestZone,
    selection: Fields,
    lane: Annotated[Lane | None, Query(description='One lane; both where none is named')] = None,
    by: Annotated[ForecastGrouping | None, Query(description='Group the slots by initiative or by pursuit')] = None,
) -> schemas.Forecast | Response:
    """Each lane's p50 and p85 finish for every slot in the order, from a Monte Carlo over the cost it closed each week.

    A lane whose arrivals outrun its closes gets no dates, and neither does one with under four
    whole weeks of closes. `by` groups the same slots, and `by=initiative` adds each initiative's
    cost closed each week and a completed one's days from its first worklog to its completion.
    """
    return selection.answer(forecast(session, dt.datetime.now(dt.UTC), zone, (lane,) if lane is not None else LANES, by))
