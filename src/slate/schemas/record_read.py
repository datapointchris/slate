"""The read of any record by its number: the kind that holds it, that kind's whole read, and its score and estimates.

`score` is null on a pursuit, and on a closed or shelved record. `estimate` is null on a pursuit,
and on a record no estimate was written for.
"""

from typing import Annotated
from typing import Literal

from pydantic import Field

from slate.schemas.idea import IdeaDetail
from slate.schemas.initiative import InitiativeDetail
from slate.schemas.issue import IssueDetail
from slate.schemas.pursuit import PursuitDetail
from slate.schemas.record_scores import RecordEstimates
from slate.schemas.record_scores import RecordScore
from slate.schemas.wire_model import WireModel


class ScoredRecord(WireModel):
    score: RecordScore | None = None
    estimate: RecordEstimates | None = None


class IssueRecord(ScoredRecord):
    kind: Literal['issue'] = 'issue'
    number: int
    record: IssueDetail


class InitiativeRecord(ScoredRecord):
    kind: Literal['initiative'] = 'initiative'
    number: int
    record: InitiativeDetail


class IdeaRecord(ScoredRecord):
    kind: Literal['idea'] = 'idea'
    number: int
    record: IdeaDetail


class PursuitRecord(WireModel):
    kind: Literal['pursuit'] = 'pursuit'
    number: int
    record: PursuitDetail


RecordRead = Annotated[IssueRecord | InitiativeRecord | IdeaRecord | PursuitRecord, Field(discriminator='kind')]
