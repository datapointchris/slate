"""What a reporter sends as a session's cost: every moment it spent at, each with its amount in each kind."""

from collections import Counter
from typing import Annotated
from typing import Self

from pydantic import AwareDatetime
from pydantic import Field
from pydantic import model_validator

from slate.schemas.record import RecordModel
from slate.schemas.weights import KindName
from slate.schemas.worklog import NonBlank

Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class MomentAmounts(RecordModel):
    key: Annotated[
        NonBlank,
        Field(description="The reporter's key for the moment, unique across sessions, such as a provider's message id"),
    ]
    spent_ts: Annotated[AwareDatetime, Field(description='When the amounts were spent; it places them in a span')]
    model: str | None = None
    subagent: Annotated[str | None, Field(description="The subagent whose transcript holds it; null for the session's own")] = None
    amounts: Annotated[dict[KindName, Amount], Field(min_length=1, description='Each kind spent at the moment, such as {"output": 141}')]


class SessionAmountsReport(RecordModel):
    """Every moment the session has spent at so far. It replaces whatever the session reported before."""

    host: str | None = None
    moments: list[MomentAmounts]

    @model_validator(mode='after')
    def each_moment_once(self) -> Self:
        repeated = sorted(key for key, seen in Counter(moment.key for moment in self.moments).items() if seen > 1)
        if repeated:
            raise ValueError(f'each moment is reported once, and these keys repeat: {", ".join(repeated)}')
        return self
