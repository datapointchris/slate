"""`GET /changes`: the audit trail after a cursor, in commit order, as trail rows or as CloudEvents."""

import datetime as dt
from typing import Final
from typing import Literal

from slate.schemas.record_change import RecordChange
from slate.schemas.resource import ResourceName
from slate.schemas.wire_model import WireModel

# The CloudEvents release each event follows, and what every slate event names as its source and its type.
SPEC_VERSION: Final = '1.0'
EVENT_SOURCE: Final = 'slate'
RESOURCE_CHANGED: Final = 'slate.resource_changed'


class ChangesRead(WireModel):
    """`changes` after the cursor asked for, oldest commit first. `next` is the cursor to ask for after them.

    `more` says another row waits after `next`. `epoch` is the stretch of the trail the cursor reads,
    which a restore from a dump ends.
    """

    changes: list[RecordChange]
    next: str
    more: bool
    epoch: int


class FeedRestored(WireModel):
    """The 410 that a cursor from before a restore answers. A reader reads the record again, then the feed from `start`."""

    error: str
    message: str
    code: Literal['feed_restored']
    epoch: int
    start: str


class ResourceChangedEvent(WireModel):
    """One write to one of slate's resources, as a CloudEvents 1.0 event in its JSON format.

    `subject` names the resource written, by its name as it stands. A trail row that two resources
    hold, such as a dependency between two issues, is an event on each. So `id` is
    `<epoch>.<row id>/records/<number>` or `<epoch>.<row id>/worklogs/<worklog id>`, and no rename
    changes it. `data` is the trail row as `GET /changes` answers it by default, with `is_own_row` true where
    the row is the resource's own rather than one hanging off it. `feedcursor` is the cursor after
    the row, which a reader passes back as `after` to resume after this event.
    """

    specversion: Literal['1.0'] = SPEC_VERSION
    id: str
    source: Literal['slate'] = EVENT_SOURCE
    type: Literal['slate.resource_changed'] = RESOURCE_CHANGED
    subject: ResourceName
    time: dt.datetime
    datacontenttype: Literal['application/json'] = 'application/json'
    feedcursor: str
    data: RecordChange
