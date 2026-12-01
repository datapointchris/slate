"""`GET /changes`: the audit trail after a cursor, in commit order."""

from pydantic import BaseModel

from slate.schemas.record_change import RecordChange


class ChangesRead(BaseModel):
    """`changes` after the cursor asked for, oldest commit first. `next` is the cursor to ask for after them.

    `more` says another row waits after `next`. `epoch` is the stretch of the trail the cursor reads,
    which a restore from a dump ends.
    """

    changes: list[RecordChange]
    next: str
    more: bool
    epoch: int
