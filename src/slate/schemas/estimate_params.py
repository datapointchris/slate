"""The set of constants every estimate draws its reference class with, and what a fit answers.

`models/estimate_params.py` says what each fitted row holds, and `services/estimate_fit.py` how a
fit scores it.
"""

import datetime as dt

from pydantic import ConfigDict

from slate.schemas.wire_model import WireModel
from slate.schemas.write_effects import Written


class EstimateParamsRead(WireModel):
    """A set of the constants: a fitted row, or the code's constants where `fitted` is false.

    Every field about the fit is null on the code's constants. `error` is the median of
    |ln(p50 / spent)| over the completed issues that the fit scored, so 0.69 is a p50 off by a
    factor of two at the median. `coverage` is the share of them whose weighted cost fell between
    the estimate's p10 and p90. `previous_error` and `previous_coverage` score the set in force
    before it, `previous_params_id`, over the same issues. `weights_id` names the weights file that
    weighed what each issue spent, null for slate's defaults, so two scores compare only under one.
    """

    model_config = ConfigDict(extra='forbid')

    id: int | None
    fitted: bool
    fitted_ts: dt.datetime | None
    fitted_by: str | None
    weights_id: int | None
    nearest: int
    other_type: float
    other_repo: float
    other_landing: float
    other_membership: float
    length_ratio: float
    paths_ratio: float
    window_start_ts: dt.datetime | None
    window_end_ts: dt.datetime | None
    targets: int | None
    error: float | None
    coverage: float | None
    previous_params_id: int | None
    previous_error: float | None
    previous_coverage: float | None
    sets_scored: int | None
    search_seconds: float | None
    search_converged: bool | None


class EstimateParamsFitted(Written):
    """The set in force after a fit, and the set in force before it.

    A fit that scored no issue writes no set, so both name the set still in force, and a warning says why.
    """

    estimate_params: EstimateParamsRead
    previous: EstimateParamsRead
