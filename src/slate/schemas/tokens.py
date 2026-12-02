"""The amounts by kind that every read of cost carries, the tokens by kind the usage report sends, and a preflight's token estimate."""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import NonNegativeInt


class TokensByKind(BaseModel):
    """Tokens by kind, never summed across kinds and never priced.

    `uncached_input` is input the model read without the prompt cache, `cache_write` input it wrote
    to the cache, `cache_read` input it read from the cache, and `output` what it wrote.
    """

    uncached_input: NonNegativeInt = 0
    cache_write: NonNegativeInt = 0
    cache_read: NonNegativeInt = 0
    output: NonNegativeInt = 0


# Each kind's amount, by the kind's name. The weights in force weigh each into one cost, and a kind they leave out at 0.
type AmountsByKind = dict[str, float]


class TokenEstimate(BaseModel):
    """The tokens by kind a preflight expected a piece of work to spend, in the kinds `TokensByKind` counts.

    A kind left null was not estimated, which differs from an estimate of zero.
    """

    model_config = ConfigDict(extra='forbid')

    uncached_input: NonNegativeInt | None = None
    cache_write: NonNegativeInt | None = None
    cache_read: NonNegativeInt | None = None
    output: NonNegativeInt | None = None
