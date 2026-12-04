"""`GET /changes`: the audit trail after a cursor, in commit order."""

from slate.schemas.record_change import RecordChange
from slate.schemas.wire_model import WireModel


class ChangesRead(WireModel):
    """`changes` after the cursor asked for, oldest commit first. `next` is the cursor to ask for after them.

    `more` says another row waits after `next`. `epoch` is the stretch of the trail the cursor reads,
    which a restore from a dump ends.
    """

    changes: list[RecordChange]
    next: str
    more: bool
    epoch: int
