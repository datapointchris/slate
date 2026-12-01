"""A weights file, as a person writes it, and the weights in force, as slate reads them back.

`WeightsFile` is the file's shape. `tests/api/test_cli_schemas.py` generates the CLI's
`weights.schema.json` from it, which `slate weights schema` prints, so a team checks its file
before applying it against what the API accepts. `docs/weights.md` says what each weight does.
"""

import datetime as dt
from typing import Annotated

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

from slate.schemas.write_effects import Written

# Each constraint is one the generated JSON Schema can state, so the schema refuses what the API refuses.
Named = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r'\S')]
KindName = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]*$')]
Weight = Annotated[float, Field(ge=0, strict=True, allow_inf_nan=False)]
Digest = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]


class CostDeclaration(BaseModel):
    """The unit cost is counted in, where the weights came from, and each kind's weight into one cost."""

    model_config = ConfigDict(extra='forbid')

    unit: Named
    basis: Named
    kinds: dict[KindName, Weight] = Field(min_length=1, json_schema_extra={'additionalProperties': False})


class ScoreWeights(BaseModel):
    """Each factor's weight in a slot's score, and how far a score moves before its slot is placed again.

    `replace_threshold` is in log2 units, so 1.0 places a slot again once its payback rate doubles or halves.
    `FactorName` in `schemas/record_scores.py` names the same factors, and an import of the scores refuses a mismatch.
    """

    # The API always sends every weight, so the schema of an answer requires each one a file may omit.
    model_config = ConfigDict(extra='forbid', json_schema_serialization_defaults_required=True)

    delay_cost_over_cost: Weight = 1.0
    focus: Weight = 0.5
    age: Weight = 0.1
    replace_threshold: Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)] = 1.0


class WeightsFile(BaseModel):
    model_config = ConfigDict(extra='forbid')

    cost: CostDeclaration
    score: ScoreWeights = ScoreWeights()


class WeightsSet(BaseModel):
    """A weights file's text, whose UTF-8 bytes slate hashes as the file's digest."""

    model_config = ConfigDict(extra='forbid')

    file: str = Field(min_length=1)


class Weights(BaseModel):
    """The weights in force: the newest applied row, or slate's defaults where none was applied.

    `id`, `applied_ts`, `applied_by` and `digest` are null on the defaults. `digest` is the sha256
    of the applied file's bytes, as `sha256sum` prints it.
    """

    model_config = ConfigDict(extra='forbid')

    id: int | None
    defaults: bool
    applied_ts: dt.datetime | None
    applied_by: str | None
    digest: Digest | None
    unit: str
    basis: str
    kinds: dict[str, float]
    score: ScoreWeights


class UndeclaredKind(BaseModel):
    """A kind some session reported that the weights in force do not declare, so it counts at weight 0, and its amount in all."""

    model_config = ConfigDict(extra='forbid')

    kind: str
    amount: float


class WeightsInForce(Weights):
    """The weights in force, with each kind reported that they leave at weight 0, by kind name."""

    undeclared_kinds: list[UndeclaredKind]


class WeightsWritten(Written):
    weights: WeightsInForce
