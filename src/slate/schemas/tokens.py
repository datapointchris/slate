"""The amounts by kind that every read of cost carries, and the token estimate a preflight once set."""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import NonNegativeInt

# Each kind's amount, by the kind's name. The weights in force weigh each into one cost, and a kind they leave out at 0.
type AmountsByKind = dict[str, float]


class TokenEstimate(BaseModel):
    """The tokens by kind a preflight expected a piece of work to spend.

    `uncached_input` is input the model reads without the prompt cache, `cache_write` input it writes
    to the cache, `cache_read` input it reads from the cache, and `output` what it writes. A kind
    left null was not estimated, which differs from an estimate of zero.
    """

    model_config = ConfigDict(extra='forbid')

    uncached_input: NonNegativeInt | None = None
    cache_write: NonNegativeInt | None = None
    cache_read: NonNegativeInt | None = None
    output: NonNegativeInt | None = None
