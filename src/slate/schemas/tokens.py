"""Amounts by kind for every read of cost, and a preflight's token estimate."""

from __future__ import annotations

from pydantic import ConfigDict
from pydantic import NonNegativeInt

from slate.schemas.wire_model import WireModel

# Each kind's amount, by the kind's name. The weights in force weigh each into one cost, and a kind they leave out at 0.
type AmountsByKind = dict[str, float]


class TokenEstimate(WireModel):
    """A preflight's estimate of a piece of work's tokens by kind, never summed across kinds and never priced.

    `uncached_input` is input read past the prompt cache, `cache_write` input written to the cache,
    `cache_read` input read from the cache, and `output` the model's own output. A kind left null
    was not estimated, which differs from an estimate of zero.
    """

    model_config = ConfigDict(extra='forbid')

    uncached_input: NonNegativeInt | None = None
    cache_write: NonNegativeInt | None = None
    cache_read: NonNegativeInt | None = None
    output: NonNegativeInt | None = None
