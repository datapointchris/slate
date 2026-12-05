"""Each committed write's `slate.resource_changed` events, exported as OTLP log records once its transaction commits.

A writing request attaches a `ResourceChangeWatch` to its session. Before each commit, the watch
reads the trail rows that the transaction wrote, which the audit trigger stamped with its
transaction id. It names their resources as `GET /changes` names them, so each record matches the
feed's event on the same row. Once the commit lands, each change is one log record. A
transaction that ends without its commit exports nothing. `POST /changes/export` sends a change
again through `export_resource_changes`, which builds its record with the same emit.

Each record's attributes take OpenTelemetry's `cloudevents.*` names. Each shared identifier takes
its `x-otel-attribute` from `fleet_library_copies/identifiers-shared-across-stores-schema.json`:
the flow, the record or the worklog, the agent session and the actor. `slate.job_run.id` is the
row's `job_run_id` whole, and `slate.upkeep.pass` is the pass id where an upkeep pass made the
write, so a warehouse query attributes each write to its pass. `fleet.kind` names the record's
kind, as every fleet log record does. Its body is the trail row as the feed serves it,
written as JSON. Its trace is the write's, read from the row's `traceparent`, so a re-send names
the request that made the change rather than the one that asked for it again.
"""

import dataclasses as dc
import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import structlog
from opentelemetry._logs import Logger
from opentelemetry._logs import SeverityNumber
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk._logs.export import LogRecordExporter
from opentelemetry.sdk._logs.export import LogRecordExportResult
from opentelemetry.sdk._logs.export import SimpleLogRecordProcessor
from opentelemetry.semconv._incubating.attributes.cloudevents_attributes import CLOUDEVENTS_EVENT_ID
from opentelemetry.semconv._incubating.attributes.cloudevents_attributes import CLOUDEVENTS_EVENT_SOURCE
from opentelemetry.semconv._incubating.attributes.cloudevents_attributes import CLOUDEVENTS_EVENT_SPEC_VERSION
from opentelemetry.semconv._incubating.attributes.cloudevents_attributes import CLOUDEVENTS_EVENT_SUBJECT
from opentelemetry.semconv._incubating.attributes.cloudevents_attributes import CLOUDEVENTS_EVENT_TYPE
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import SessionTransaction

from slate import models
from slate.models.upkeep_pass import PASS_STAMP
from slate.schemas.change_feed import EVENT_SOURCE
from slate.schemas.change_feed import RESOURCE_CHANGED
from slate.schemas.change_feed import SPEC_VERSION
from slate.services.resource_change_events import ResourceChange
from slate.services.resource_change_events import resource_changes
from slate.tracing.tracer_provider import service_resource

logger = structlog.get_logger()

WATCH = 'resource_changed_watch'
# The version of this record's attributes, which a reader of the warehouse branches on.
EVENT_SCHEMA_VERSION = '1'
# The row's `job_run_id` whole, and the upkeep pass that made the write where one did.
JOB_RUN_ATTRIBUTE = 'slate.job_run.id'
UPKEEP_PASS_ATTRIBUTE = 'slate.upkeep.pass'
# The instrumentation scope of a record that `POST /changes/export` sends again. The commit's
# export emits under `RESOURCE_CHANGED`.
RESENT_SCOPE = 'slate.changes.export'
# The longest a re-send waits on the collector, retries included. The request holds a worker
# thread while it waits, and its caller asks again after a 502.
RESEND_EXPORT_SECONDS = 5
WRITE_TRACE = TraceContextTextMapPropagator()

IDENTIFIERS_COPY = Path(__file__).parents[1] / 'schemas' / 'fleet_library_copies' / 'identifiers-shared-across-stores-schema.json'
IDENTIFIER_ATTRIBUTES: dict[str, str] = {
    name: definition['x-otel-attribute']
    for name, definition in json.loads(IDENTIFIERS_COPY.read_text())['properties'].items()
    if definition.get('x-otel-attribute')
}


@dc.dataclass
class ResourceChangeWatch:
    """The logger that sends each record, the changes read before the commit, and the last trail row read.

    A session that commits a savepoint, as a test's does, keeps one transaction across commits, so
    each commit reads only the rows after the last one read.
    """

    logs: Logger
    pending: list[ResourceChange] = dc.field(default_factory=list)
    read_through: int = 0


def watch_resource_changes(session: Session, logs: Logger) -> None:
    session.info[WATCH] = ResourceChangeWatch(logs)


def log_record_attributes(change: ResourceChange) -> dict[str, str | int]:
    """The change's CloudEvents attributes under OpenTelemetry's names, and each shared identifier it carries."""
    attributes: dict[str, str | int] = {
        'fleet.kind': RESOURCE_CHANGED,
        'fleet.schema_version': EVENT_SCHEMA_VERSION,
        CLOUDEVENTS_EVENT_ID: change.event_id,
        CLOUDEVENTS_EVENT_SOURCE: EVENT_SOURCE,
        CLOUDEVENTS_EVENT_SPEC_VERSION: SPEC_VERSION,
        CLOUDEVENTS_EVENT_TYPE: RESOURCE_CHANGED,
        CLOUDEVENTS_EVENT_SUBJECT: change.resource.name,
    }
    identifiers: dict[str, Any] = {
        'flow': change.row.flow_id,
        'slate-record': change.resource.record,
        'slate-worklog': change.resource.worklog,
        'claude-session': change.row.session_id,
        'actor': change.row.actor,
    }
    attributes.update((IDENTIFIER_ATTRIBUTES[name], value) for name, value in identifiers.items() if value is not None)
    if stamp := change.row.job_run_id:
        attributes[JOB_RUN_ATTRIBUTE] = stamp
        if stamp.startswith(PASS_STAMP) and stamp.removeprefix(PASS_STAMP).isdigit():
            attributes[UPKEEP_PASS_ATTRIBUTE] = int(stamp.removeprefix(PASS_STAMP))
    return attributes


@event.listens_for(Session, 'before_commit')
def read_written_changes(session: Session) -> None:
    """Flush what is pending, then read the transaction's own trail rows while it can still read them."""
    watch: ResourceChangeWatch | None = session.info.get(WATCH)
    if watch is None:
        return
    session.flush()
    written = select(models.RecordChange).where(
        models.RecordChange.xact_id == func.pg_current_xact_id_if_assigned(), models.RecordChange.id > watch.read_through
    )
    rows = session.scalars(written.order_by(models.RecordChange.id)).all()
    if not rows:
        watch.pending = []
        return
    epoch = session.scalar(select(func.max(models.FeedEpoch.id)))
    watch.pending = resource_changes(session, rows, epoch or 0)
    watch.read_through = max((row.id for row in rows), default=watch.read_through)


@event.listens_for(Session, 'after_commit')
def export_written_changes(session: Session) -> None:
    watch: ResourceChangeWatch | None = session.info.get(WATCH)
    if watch is None or not watch.pending:
        return
    pending, watch.pending = watch.pending, []
    emit_resource_changes(watch.logs, pending)
    logger.debug('resource_changes_exported', events=len(pending))


def emit_resource_changes(logs: Logger, changes: Sequence[ResourceChange]) -> None:
    """Each change as one `slate.resource_changed` log record, dated at its row's write and set in its trace."""
    for change in changes:
        logs.emit(
            timestamp=int(change.row.changed_ts.timestamp() * 1e9),
            observed_timestamp=time.time_ns(),
            context=WRITE_TRACE.extract({'traceparent': change.row.traceparent or ''}),
            severity_number=SeverityNumber.INFO,
            severity_text='INFO',
            event_name=RESOURCE_CHANGED,
            body=change.data.model_dump_json(),
            attributes=log_record_attributes(change),
        )


def export_resource_changes(changes: Sequence[ResourceChange], exporters: Sequence[LogRecordExporter]) -> bool:
    """Send each change to every exporter now, as the record its commit emitted, and answer whether every exporter took them.

    `emit_resource_changes` builds the records under slate's service resource, as it builds the
    commit's. Their instrumentation scope is `RESENT_SCOPE`, so a reader of the stored records
    tells a re-send from the commit's export. In opentelemetry-sdk 1.45, `BatchProcessor.force_flush`
    answers true whether or not the exporter succeeded. So the records go to each exporter directly,
    and its `LogRecordExportResult` is read.
    """
    built = InMemoryLogRecordExporter()
    provider = LoggerProvider(resource=service_resource())
    provider.add_log_record_processor(SimpleLogRecordProcessor(built))
    emit_resource_changes(provider.get_logger(RESENT_SCOPE), changes)
    records = built.get_finished_logs()
    return all(exporter.export(records) is LogRecordExportResult.SUCCESS for exporter in exporters)


@event.listens_for(Session, 'after_transaction_end')
def drop_unexported_changes(session: Session, transaction: SessionTransaction) -> None:
    """A transaction that ends without its commit wrote nothing, so none of its changes is exported."""
    watch: ResourceChangeWatch | None = session.info.get(WATCH)
    if watch is not None and transaction.parent is None:
        watch.pending.clear()
