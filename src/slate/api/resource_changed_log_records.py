"""Every writing request's changes go out as `slate.resource_changed` log records once it commits.

`resource_changed_logs` names the logger from the provider `create_api` was given, with the
exporters a re-send waits on. It names none where the API was given no provider, as a test's API
is, or where the settings leave the export off. `watch_resource_changed` runs on every route, and
watches a writing request's session.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import Request
from opentelemetry._logs import Logger
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import LogRecordExporter

from slate.api.callers import SAFE_METHODS
from slate.api.callers import DbSession
from slate.config import ResourceChangedLogSettings
from slate.schemas.change_feed import RESOURCE_CHANGED
from slate.tracing.resource_changed_log_records import watch_resource_changes


@dataclass(frozen=True)
class ResourceChangedLogs:
    """The logger that emits each commit's records, and the exporters that `POST /changes/export` sends to and waits on."""

    logs: Logger
    resend_exporters: Sequence[LogRecordExporter]


def resource_changed_logs(
    settings: ResourceChangedLogSettings, logger_provider: LoggerProvider | None, resend_exporters: Sequence[LogRecordExporter]
) -> ResourceChangedLogs | None:
    if logger_provider is None or not settings.export:
        return None
    return ResourceChangedLogs(logger_provider.get_logger(RESOURCE_CHANGED), resend_exporters)


def watch_resource_changed(request: Request, session: DbSession) -> None:
    export: ResourceChangedLogs | None = request.app.state.resource_changed_logs
    if export is None or request.method in SAFE_METHODS:
        return
    watch_resource_changes(session, export.logs)
