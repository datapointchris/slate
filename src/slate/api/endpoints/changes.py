"""The change feed: the audit trail after a cursor, in commit order, for any reader that keeps its place."""

from typing import Annotated
from typing import Any

from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from starlette.responses import Response

from slate import schemas
from slate.api.callers import DbSession
from slate.api.cloudevents_answers import AsksForCloudEvents
from slate.api.cloudevents_answers import cloudevents_answer
from slate.api.cloudevents_answers import serves_cloudevents
from slate.api.feed_cursor import FEED_CURSOR_HEADER
from slate.api.feed_cursor import feed_cursor_answered
from slate.api.read_declarations import answers_untagged
from slate.api.resource_changed_log_records import ResourceChangedLogs
from slate.logger import OTLP_LOG_ENDPOINT_VARIABLES
from slate.schemas.change_feed import FEED_PAGE
from slate.services.change_feed import Cursor
from slate.services.change_feed import read_feed
from slate.services.resource_change_events import named_changes
from slate.services.resource_change_events import resource_changed_events
from slate.services.row_limit import CappedRowLimit
from slate.tracing.resource_changed_log_records import export_resource_changes

router = APIRouter()


NEXT_CURSOR_ANSWERED = feed_cursor_answered('The `next` cursor, after every row this read went past, under either media type')
FEED_RESTORED_ANSWERED: dict[int | str, dict[str, Any]] = {
    status.HTTP_410_GONE: {'model': schemas.FeedRestored, 'description': 'The cursor was read before the trail was restored from a dump'}
}


@router.get('', response_model=schemas.ChangesRead, status_code=status.HTTP_200_OK, responses=NEXT_CURSOR_ANSWERED | FEED_RESTORED_ANSWERED)
@serves_cloudevents(schemas.ResourceChangedEvent)
@answers_untagged(because='it answers from a cursor, and reads every trail row, those of agent_sessions among them')
def read(
    session: DbSession,
    response: Response,
    cloudevents: AsksForCloudEvents,
    after: Annotated[str | None, Query(description='The `next` an earlier read answered. Omitted, the read starts at the epoch.')] = None,
    limit: CappedRowLimit = FEED_PAGE,
) -> schemas.ChangesRead | Response:
    """Each trail row after `after`, oldest commit first, up to `limit`.

    A row is served once every transaction older than its own has ended, so a write that commits
    late is still served after a cursor past a later row. Rows written before the feed existed are
    never served. A cursor read before the trail was restored from a dump answers 410 with
    `code: feed_restored`, the new `epoch` and its `start`, which a reader reads from again.

    Under `Accept: application/cloudevents-batch+json` it answers each row as a
    `slate.resource_changed` event on each record or worklog the row changed, and leaves out a row
    that changed none. `Slate-Feed-Cursor` is then the `next` cursor, which moves past every row
    read, and each event's `feedcursor` is the cursor after its own row. The default answer carries
    `next` in that header too.
    """
    page = read_feed(session, None if after is None else Cursor.parse(after), limit)
    headers = {FEED_CURSOR_HEADER: str(page.next)}
    if cloudevents:
        return cloudevents_answer(resource_changed_events(session, page.rows, page.epoch), headers)
    response.headers.update(headers)
    return schemas.ChangesRead(
        changes=[schemas.RecordChange.model_validate(row) for row in page.rows],
        next=str(page.next),
        more=page.more,
        epoch=page.epoch.id,
    )


@router.post('/export', response_model=schemas.ChangesExported, status_code=status.HTTP_200_OK)
def export(body: schemas.ChangesExport, session: DbSession, request: Request) -> schemas.ChangesExported:
    """Send the log collector each `slate.resource_changed` record that `ids` names again, as its commit's export built it.

    A reader that finds an event missing downstream, such as the warehouse's gap fill, hands its id
    back here. It answers once the collector took every record, under `sent`. `unknown` is each id
    that names no event of the feed's current epoch. It writes nothing.

    It answers 409 where `SLATE_EXPORT_RESOURCE_CHANGED_LOGS` is not `true`, or where no OTLP endpoint is
    set, because nothing would leave. It answers 502 where the collector refused the records or
    took none within `RESEND_EXPORT_SECONDS`, so the reader keeps its place and asks again.
    """
    logs: ResourceChangedLogs | None = request.app.state.resource_changed_logs
    if logs is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            'SLATE_EXPORT_RESOURCE_CHANGED_LOGS is not true here, so slate exports no slate.resource_changed record',
        )
    if not logs.resend_exporters:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f'no OTLP log endpoint is set here, so nothing would leave; set {" or ".join(OTLP_LOG_ENDPOINT_VARIABLES)}',
        )
    changes = named_changes(session, body.ids)
    # The export waits on the collector, so the connection goes back to the pool first.
    session.close()
    if changes and not export_resource_changes(changes, logs.resend_exporters):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f'the log collector refused the {len(changes)} records; ask again')
    sent = {change.event_id for change in changes}
    asked = list(dict.fromkeys(body.ids))
    return schemas.ChangesExported(sent=[i for i in asked if i in sent], unknown=[i for i in asked if i not in sent])
