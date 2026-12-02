"""Each open record's placed score at the end of each day in a window, replayed from the audit trail."""

import datetime as dt
from typing import Annotated

from pydantic import BaseModel
from pydantic import Field


class RecordPlacedScores(BaseModel):
    """One record's placed score by day."""

    number: int
    scores: Annotated[
        list[float | None],
        Field(description='The placed score at the end of each day in `days`, in the same order; null on a day it had none'),
    ]


class PlacedScoreDays(BaseModel):
    """Every open idea, initiative and issue whose placed score is set or was written inside the window.

    An upkeep finish writes a record's placed score, and the audit trail keeps each write, so a
    day's score is the last one written by that day's end. A record that no write moved inside the
    window holds its score of now on every day.
    """

    zone: Annotated[str, Field(description='The IANA zone the days are calendar days in')]
    days: Annotated[list[dt.date], Field(description='Each calendar day the window touches, oldest first')]
    records: list[RecordPlacedScores]
