"""Every writing request's changes go out as `slate.resource_changed` log records once it commits.

`resource_changed_logs` names the logger from the provider `create_api` was given. It names none
where the API was given no provider, as a test's API is, or where the settings leave the export
off. `watch_resource_changed` runs on every route, and watches a writing request's session.
"""

from fastapi import Request
from opentelemetry._logs import Logger
from opentelemetry.sdk._logs import LoggerProvider

from slate.api.callers import SAFE_METHODS
from slate.api.callers import DbSession
from slate.config import ResourceChangedLogSettings
from slate.schemas.change_feed import RESOURCE_CHANGED
from slate.tracing.resource_changed_log_records import watch_resource_changes


def resource_changed_logs(settings: ResourceChangedLogSettings, logger_provider: LoggerProvider | None) -> Logger | None:
    return None if logger_provider is None or not settings.export else logger_provider.get_logger(RESOURCE_CHANGED)


def watch_resource_changed(request: Request, session: DbSession) -> None:
    logs: Logger | None = request.app.state.resource_changed_logs
    if logs is None or request.method in SAFE_METHODS:
        return
    watch_resource_changes(session, logs)
