"""An agent session's read, with what it spent in each worklog and outside them."""

import datetime as dt

from slate.schemas.record import RecordModel
from slate.schemas.tokens import AmountsByKind
from slate.schemas.write_effects import Written


class SessionSpan(RecordModel):
    """The session's time in one worklog, and each kind it spent there: null while no moment it reported landed there."""

    worklog: str
    record_number: int
    started_ts: dt.datetime
    ended_ts: dt.datetime | None = None
    amounts: AmountsByKind | None = None


class AgentSession(RecordModel):
    """A session slate has seen, with what it spent by kind: in all, in each span, and outside every worklog.

    `message_count` counts the moments slate holds for it. `usage_reported_ts` is when a report last
    changed them, and null until one has. Each sum is null while no moment it covers was reported.
    `amounts_outside_worklogs` is a count once the session reported any moment, and zero when every
    one fell in a worklog, so a session working only inside worklogs never reads as unreported.
    Each `amounts` holds every kind spent.
    """

    id: str
    host: str | None = None
    first_seen_ts: dt.datetime
    usage_reported_ts: dt.datetime | None = None
    message_count: int
    amounts: AmountsByKind | None = None
    amounts_outside_worklogs: AmountsByKind | None = None
    spans: list[SessionSpan]


class SessionWritten(Written):
    session: AgentSession
