"""When each lane's open work finishes: a Monte Carlo over its weekly closes, run onto the order."""

import datetime as dt
from typing import Annotated
from typing import Literal

from pydantic import Field

from slate.schemas.record import RecordModel

Lane = Literal['initiative', 'free']
ForecastGrouping = Literal['initiative', 'pursuit']
# What a slot's cost left came from: the score's own bases, or an initiative's estimate where it is larger than its issues' cost left.
SlotCostBasis = Literal[
    'estimate', 'median_of_open', 'median_of_all_open', 'no_estimate', 'past_median', 'initiative_estimate', 'drawn_initiative_estimate'
]


class WeekOfFlow(RecordModel):
    """One whole week of a lane's history: the cost it closed, and the cost of the work filed into it."""

    week_start: Annotated[dt.date, Field(description="The Monday the week starts on, in the read's zone")]
    closed: float
    arrived: float


class SlotForecast(RecordModel):
    """One slot of a lane, in the order, with what it and the slots ahead of it have left to cost."""

    position: Annotated[int, Field(description='1 for the slot taken first')]
    number: int
    kind: Literal['initiative', 'issue']
    title: str
    cost_left: float
    cost_basis: Annotated[
        SlotCostBasis,
        Field(description='What priced its cost left. drawn_initiative_estimate is an estimate drawn at read time, never stored'),
    ]
    cost_ahead: Annotated[float, Field(description='What every slot ahead of it in the lane has left')]
    p50_weeks: Annotated[int | None, Field(description='Weeks until half the runs finish it; null past the horizon or with no forecast')]
    p85_weeks: int | None
    p50_date: dt.date | None
    p85_date: dt.date | None
    initiative: Annotated[int | None, Field(description="An issue's initiative; an initiative's slot names itself")]
    pursuits: list[int]


class LaneForecast(RecordModel):
    """One lane: its history's rates, whether it can finish, and each slot's finish."""

    lane: Lane
    weeks_of_closes: Annotated[
        int, Field(description='Whole weeks since the lane first closed work with a recorded cost, at most the window')
    ]
    too_little_history: bool
    closed_per_week: Annotated[float | None, Field(description='The mean cost closed a week; null with too little history')]
    arriving_per_week: float | None
    no_finish: Annotated[bool, Field(description='Arrivals outrun closes, so no slot gets a date')]
    note: Annotated[str | None, Field(description='Why no slot has a date, as the CLI prints it; null where they have one')]
    weeks: list[WeekOfFlow]
    slots: list[SlotForecast]


class WeekClosed(RecordModel):
    week_start: dt.date
    closed: float


class ForecastGroup(RecordModel):
    """The slots of one initiative or pursuit, finishing when the last of them does."""

    number: Annotated[int | None, Field(description='The initiative or pursuit; null for the slots in none')]
    title: str | None
    status: Annotated[str | None, Field(description="The initiative's or pursuit's status")]
    slots: Annotated[list[int], Field(description="The group's slots, in the order")]
    p50_date: Annotated[dt.date | None, Field(description="Its last slot's p50 date; null where any slot has none")]
    p85_date: dt.date | None
    closed_by_week: Annotated[
        list[WeekClosed] | None, Field(description="An initiative's cost closed each week of the window; null for a pursuit")
    ]
    closed_per_week: float | None
    days_to_complete: Annotated[
        float | None, Field(description="A completed initiative's days from its first worklog to its completion; null while open")
    ]


class Forecast(RecordModel):
    generated_ts: dt.datetime
    zone: str
    unit: Annotated[str, Field(description='The cost unit of the weights in force, which every cost here counts in')]
    weeks_of_history: Annotated[int, Field(description='The whole weeks before this one that the rates may read')]
    runs: int
    horizon_weeks: Annotated[int, Field(description='How far a run looks; a slot no run finishes inside it has no date')]
    lanes: list[LaneForecast]
    by: ForecastGrouping | None
    groups: Annotated[list[ForecastGroup], Field(description='Each initiative or pursuit `by` names; empty without `by`')]
