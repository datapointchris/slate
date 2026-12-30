"""The cost rates a push sets, the rates in force as slate reads them back, and what a price reads beside an estimate.

A push is the body `slate cost-rates set --file` sends: one row per event and run kind, each with
the window the warehouse measured it over, how many events stood behind it, and each kind's p50
and p90 amount of one event. `models/cost_rate.py` says what each row holds.
"""

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated
from typing import Self

from pydantic import AwareDatetime
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

from slate.models.cost_rate import CostEvent
from slate.schemas.weights import KindName
from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written

Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class CostRateSet(WireModel):
    """One event's rate under one run kind.

    A null or absent `run_kind` is the rate across every run kind, and the empty string a person's session.
    """

    model_config = ConfigDict(extra='forbid')

    event: CostEvent
    run_kind: str | None = None
    window_start_ts: AwareDatetime
    window_end_ts: AwareDatetime
    count: int = Field(ge=1)
    p50: dict[KindName, Amount] = Field(min_length=1)
    p90: dict[KindName, Amount] = Field(min_length=1)

    @model_validator(mode='after')
    def holds_one_window_and_one_set_of_kinds(self) -> Self:
        if self.window_start_ts >= self.window_end_ts:
            raise ValueError('window_start_ts must come before window_end_ts')
        if self.p50.keys() != self.p90.keys():
            raise ValueError(f'p50 names {sorted(self.p50)} and p90 names {sorted(self.p90)}, and both must name the same kinds')
        return self


class CostRatesSet(WireModel):
    """The rows a push sets. Each event and run kind appears once, and every row the push leaves out stays as it is.

    `replace` sets exactly these rows: each as given, past the guards that keep a held rate against a
    thin or older row, and every row in force that the push leaves out is removed.
    """

    model_config = ConfigDict(extra='forbid')

    rates: list[CostRateSet] = Field(min_length=1)
    replace: bool = False

    @model_validator(mode='after')
    def names_each_rate_once(self) -> Self:
        seen: set[tuple[str, str | None]] = set()
        for rate in self.rates:
            key = (rate.event, rate.run_kind)
            if key in seen:
                raise ValueError(f'the push names {rate.event} under run kind {rate.run_kind!r} twice')
            seen.add(key)
        return self


class CostRate(WireModel):
    """One rate in force: the event, its run kind, its window and count, each kind's p50 and p90, and the push that set it."""

    model_config = ConfigDict(extra='forbid')

    event: CostEvent
    run_kind: str | None
    window_start_ts: dt.datetime
    window_end_ts: dt.datetime
    count: int
    p50: dict[str, float]
    p90: dict[str, float]
    pushed_ts: dt.datetime
    pushed_by: str


class CostRates(WireModel):
    """Every rate in force, by event and then run kind. Empty until a push sets one, and the size gate reads Unknown until then."""

    model_config = ConfigDict(extra='forbid')

    rates: list[CostRate]


class CostRatesWritten(Written):
    cost_rates: CostRates


@dataclass(frozen=True)
class Pricing:
    """What a price reads beside an estimate: every rate in force, and the unit and kinds of the weights in force. No answer carries it."""

    rates: tuple[CostRate, ...]
    unit: str
    kinds: Mapping[str, float]
