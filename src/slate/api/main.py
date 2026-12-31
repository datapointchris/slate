import threading
from collections.abc import AsyncGenerator
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import FastAPI
from fastapi import status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.utils import is_body_allowed_for_status_code
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import LogRecordExporter
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match

from slate.api import API_PREFIX
from slate.api.callers import get_current_caller
from slate.api.callers import mark_request_on_session
from slate.api.claimed_records import refuse_unchecked_claimed_record_routes
from slate.api.conditional_reads import AnsweredWithoutComposing
from slate.api.conditional_reads import ConditionalReadAnswers
from slate.api.conditional_reads import answer_unchanged_reads
from slate.api.conditional_reads import answer_without_composing
from slate.api.connection_admission import RETRY_AFTER_SECONDS
from slate.api.connection_admission import ConnectionAdmission
from slate.api.connection_admission import NoPlaceFree
from slate.api.connection_admission import refused_a_place
from slate.api.endpoints import artifacts
from slate.api.endpoints import changes
from slate.api.endpoints import checks
from slate.api.endpoints import claims
from slate.api.endpoints import comments
from slate.api.endpoints import cost_rates
from slate.api.endpoints import documents
from slate.api.endpoints import estimate_params
from slate.api.endpoints import focus
from slate.api.endpoints import forecasts
from slate.api.endpoints import ideas
from slate.api.endpoints import initiatives
from slate.api.endpoints import issues
from slate.api.endpoints import labels
from slate.api.endpoints import pursuits
from slate.api.endpoints import queue
from slate.api.endpoints import records
from slate.api.endpoints import repos
from slate.api.endpoints import sessions
from slate.api.endpoints import tags
from slate.api.endpoints import totals
from slate.api.endpoints import upkeep
from slate.api.endpoints import vocabulary
from slate.api.endpoints import weights
from slate.api.endpoints import worklogs
from slate.api.field_selection import select_fields
from slate.api.hard_to_read_sentence_checks import check_sender
from slate.api.hard_to_read_sentence_checks import watch_text_written
from slate.api.openapi_additions import APIPublishingFieldGroupsAndMediaTypeAnswers
from slate.api.protected_resource import add_protected_resource_route
from slate.api.request_logging import RequestLoggingMiddleware
from slate.api.resource_changed_log_records import resource_changed_logs
from slate.api.resource_changed_log_records import watch_resource_changed
from slate.api.retired_record_refusal import refusal_behind_a_fold
from slate.api.upkeep_pass_header import stamp_upkeep_pass
from slate.config import Settings
from slate.config import get_settings
from slate.database.session import POOL_CONNECTIONS
from slate.database.session import get_db_engine
from slate.database.unavailable import postgres_unavailable
from slate.logger import initialize_log_export
from slate.logger import initialize_logging
from slate.logger import otlp_log_exporters
from slate.logger import shut_down_log_export
from slate.tracing.resource_changed_log_records import RESEND_EXPORT_SECONDS
from slate.tracing.tracer_provider import initialize_tracing
from slate.tracing.tracer_provider import instrument_api
from slate.tracing.tracer_provider import shut_down_tracing

logger = structlog.get_logger()

VALIDATION_SCOPES = ('body', 'query', 'path', 'header', 'cookie')

# How long a stopping API keeps sending the checks it queued. The pod's grace period also covers
# uvicorn's drain and the flush of its spans and log records.
SENTENCE_CHECKS_STOP_SECONDS = 2

# Every resource router and the prefix it serves under `API_PREFIX`, one noun each.
RESOURCE_ROUTERS: tuple[tuple[str, APIRouter], ...] = (
    ('/artifacts', artifacts.router),
    ('/changes', changes.router),
    ('/checks', checks.router),
    ('/claims', claims.router),
    ('/comments', comments.router),
    ('/cost-rates', cost_rates.router),
    ('/pursuits', pursuits.router),
    ('/documents', documents.router),
    ('/estimate-params', estimate_params.router),
    ('/focus', focus.router),
    ('/forecasts', forecasts.router),
    ('/ideas', ideas.router),
    ('/initiatives', initiatives.router),
    ('/issues', issues.router),
    ('/labels', labels.router),
    ('/queue', queue.router),
    ('/records', records.router),
    ('/repos', repos.router),
    ('/sessions', sessions.router),
    ('/tags', tags.router),
    ('/totals', totals.router),
    ('/upkeep', upkeep.router),
    ('/vocabulary', vocabulary.router),
    ('/weights', weights.router),
    ('/worklogs', worklogs.router),
)


def route_templates(routers: Sequence[tuple[str, APIRouter]]) -> dict[tuple[str, Callable[..., Any]], str]:
    """Each endpoint's full path template, by method and endpoint.

    FastAPI hands a dependency the route as its router declared it, without the prefixes it was
    included under, so the scope gate reads the template from this table instead.
    """
    return {
        (method, route.endpoint): f'{API_PREFIX}{prefix}{route.path}'
        for prefix, router in routers
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }


def operation_id(route: APIRoute) -> str:
    """`issues_read_many`: the route's collection, then its handler's name.

    The generated client names each request function after it, as `IssuesReadMany`. A handler's
    name alone repeats across routers, and FastAPI's default spells out the path and method.
    """
    collection = route.path_format.removeprefix(API_PREFIX).split('/')[1].replace('-', '_')
    return f'{collection}_{route.name.rstrip("_")}'


def error_response(status_code: int, message: str, headers: Mapping[str, str] | None = None, **fields: Any) -> Response:
    """Answer an error as `{"error": <status phrase>, "message": <reason>}`.

    `message` is always a string, so a client reads one field to say what went wrong. Anything a
    caller reads beyond the reason rides beside the two.
    """
    if not is_body_allowed_for_status_code(status_code):
        return Response(status_code=status_code, headers=headers)
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        phrase = str(status_code)
    content = {'error': phrase, 'message': message, **jsonable_encoder(fields)}
    return JSONResponse(status_code=status_code, content=content, headers=headers)


def refused_field(error: Mapping[str, Any]) -> str:
    """The refused field's name, dotted below the part of the request that carried it."""
    loc = [str(segment) for segment in error.get('loc', ())]
    if loc and loc[0] in VALIDATION_SCOPES:
        loc = loc[1:]
    return '.'.join(loc)


def validation_message(errors: Sequence[dict[str, Any]]) -> str:
    """Each refused field as `field: reason`."""
    parts = []
    for error in errors:
        field = refused_field(error)
        parts.append(f'{field}: {error["msg"]}' if field else error['msg'])
    return '; '.join(parts)


def allowed_methods(request) -> str:
    """Every method a route on this path takes. Each method is its own route, and Starlette's `Allow` names only the first."""
    methods: set[str] = set()
    for route in request.app.routes:
        match, _ = route.matches(request.scope)
        if match != Match.NONE:
            methods.update(getattr(route, 'methods', None) or ())
    return ', '.join(sorted(methods))


async def http_exception_handler(request, exc):
    """A dict detail carries its reason under `message`, and each other key becomes a field beside it."""
    log = logger.error if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR else logger.warning
    log('api_http_error', path=request.url.path, error=str(exc))
    if isinstance(exc.detail, dict):
        fields = dict(exc.detail)
        return error_response(exc.status_code, str(fields.pop('message', '')), exc.headers, **fields)
    # The router's own 404 and 405 carry only the status phrase, so these name the path instead.
    if exc.status_code == status.HTTP_404_NOT_FOUND and exc.detail == HTTPStatus.NOT_FOUND.phrase:
        return error_response(exc.status_code, f'no route answers {request.url.path}', exc.headers)
    if exc.status_code == status.HTTP_405_METHOD_NOT_ALLOWED and exc.detail == HTTPStatus.METHOD_NOT_ALLOWED.phrase:
        allow = allowed_methods(request)
        headers = {**(exc.headers or {}), 'Allow': allow}
        return error_response(exc.status_code, f'{request.url.path} takes {allow}, not {request.method}', headers)
    return error_response(exc.status_code, str(exc.detail), exc.headers)


async def request_validation_exception_handler(request, exc):
    """`errors` keeps FastAPI's list, so a client can mark each refused field.

    A body field that the request type does not name adds `code` `unknown_field`, and `field` names the first.
    """
    logger.warning('api_validation_error', path=request.url.path, error=str(exc))
    errors = jsonable_encoder(exc.errors())
    unknown = [refused_field(error) for error in errors if error.get('type') == 'extra_forbidden']
    fields: dict[str, Any] = {'errors': errors}
    if unknown:
        fields |= {'code': 'unknown_field', 'field': unknown[0]}
    return error_response(status.HTTP_422_UNPROCESSABLE_CONTENT, validation_message(errors), **fields)


def database_error_handler(settings: Settings) -> Callable[[Request, Exception], Awaitable[Response]]:
    """The handler for a database error, which reads `settings`' Postgres where a fold explains the error.

    A request Postgres cannot serve answers 503. A write whose record a fold retired while it waited
    answers 409 naming where the record's rows went, as a write through the redirect does. Every
    other database error raises on to `unhandled_exception_handler`.
    """

    async def handle(request: Request, exc: Exception) -> Response:
        if not isinstance(exc, DBAPIError):
            raise exc
        refusal = await run_in_threadpool(refusal_behind_a_fold, settings, exc)
        if refusal is not None:
            logger.warning('api_write_behind_a_fold', path=request.url.path, detail=refusal)
            return error_response(status.HTTP_409_CONFLICT, refusal)
        if not postgres_unavailable(exc):
            raise exc
        logger.error('api_postgres_unavailable', path=request.url.path, error=str(exc), error_type=type(exc.orig).__name__)
        return error_response(status.HTTP_503_SERVICE_UNAVAILABLE, 'Postgres is unavailable')

    return handle


async def pool_timeout_handler(request: Request, exc: Exception) -> Response:
    """A checkout that waited past the pool's timeout answers 503, since every connection was busy rather than broken."""
    logger.error('api_pool_exhausted', path=request.url.path, error=str(exc))
    message = f'every pooled Postgres connection stayed busy past the pool timeout; retry after {RETRY_AFTER_SECONDS} s'
    return error_response(status.HTTP_503_SERVICE_UNAVAILABLE, message, {'Retry-After': str(RETRY_AFTER_SECONDS)})


async def unhandled_exception_handler(request, exc):
    logger.error('api_unhandled_error', path=request.url.path, error=str(exc), error_type=type(exc).__name__)
    return error_response(status.HTTP_500_INTERNAL_SERVER_ERROR, f'Internal server error: {type(exc).__name__}')


def add_probe_routes(api: FastAPI, settings: Settings) -> None:
    """`/health` answers while the process can serve, and `/ready` once Postgres has answered once.

    Every replica shares Postgres, so a later outage leaves the pod in the Service, and each
    request answers its own 503 through `database_error_handler`.
    """
    postgres_answered = threading.Event()

    def health() -> dict[str, str]:
        return {'status': 'ok'}

    def ready() -> Response:
        if not postgres_answered.is_set():
            try:
                with get_db_engine(settings).connect() as connection:
                    connection.execute(text('SELECT 1'))
            except Exception as exc:
                logger.warning('not_ready', reason='postgres', error=str(exc))
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={'status': 'unavailable', 'postgres': str(exc)}
                )
            postgres_answered.set()
            logger.info('ready', postgres='answered')
        return JSONResponse(content={'status': 'ok', 'postgres': 'answered'})

    api.add_api_route('/health', health, methods=['GET'], include_in_schema=False)
    api.add_api_route('/ready', ready, methods=['GET'], include_in_schema=False)


def create_api(
    settings: Settings,
    tracer_provider: TracerProvider | None = None,
    logger_provider: LoggerProvider | None = None,
    resend_exporters: Sequence[LogRecordExporter] = (),
) -> FastAPI:
    """The API, its spans and log records made by the providers given, else by whichever the process installed.

    `resend_exporters` take each `slate.resource_changed` record that `POST /changes/export` sends again.
    """
    sentence_checks = check_sender(settings, logger_provider)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.settings = settings
        logger.info('api_started', sentence_checks=settings.hard_to_read_sentences.url)
        yield
        # uvicorn has stopped accepting connections and drained in-flight requests by now.
        get_db_engine(settings).dispose()
        if sentence_checks is not None:
            await run_in_threadpool(sentence_checks.stop, SENTENCE_CHECKS_STOP_SECONDS)
        if tracer_provider is not None:
            shut_down_tracing(tracer_provider)
        if logger_provider is not None:
            shut_down_log_export(logger_provider)
        logger.info('api_stopped')

    api = APIPublishingFieldGroupsAndMediaTypeAnswers(
        title=settings.fastapi.title,
        description=settings.fastapi.description,
        lifespan=lifespan,
        docs_url=f'{API_PREFIX}/docs',
        redoc_url=f'{API_PREFIX}/redoc',
        openapi_url=f'{API_PREFIX}/openapi.json',
        generate_unique_id_function=operation_id,
    )
    # Inside the request log, so an answer held for later readers never carries this request's id.
    api.add_middleware(ConditionalReadAnswers)
    # Inside the request log, so a request refused a place is logged, and outside every read, so a waiting one holds no thread.
    api.add_middleware(ConnectionAdmission, places=POOL_CONNECTIONS)
    api.add_middleware(RequestLoggingMiddleware)

    every_route = [
        Depends(mark_request_on_session),
        Depends(get_current_caller),
        Depends(stamp_upkeep_pass),
        Depends(watch_text_written),
        Depends(watch_resource_changed),
        Depends(select_fields),
        Depends(answer_unchanged_reads),
    ]
    v1 = APIRouter(prefix=API_PREFIX)
    for prefix, router in RESOURCE_ROUTERS:
        v1.include_router(router, prefix=prefix, dependencies=every_route)
    api.include_router(v1)
    api.state.tracer_provider = tracer_provider
    api.state.route_templates = route_templates(RESOURCE_ROUTERS)
    refuse_unchecked_claimed_record_routes(RESOURCE_ROUTERS)
    api.state.hard_to_read_sentence_checks = sentence_checks
    api.state.resource_changed_logs = resource_changed_logs(settings.resource_changed_logs, logger_provider, resend_exporters)
    add_probe_routes(api, settings)
    if settings.fastapi.public_url:
        add_protected_resource_route(api, settings.fastapi.public_url, settings.oidc.issuer)

    api.add_exception_handler(AnsweredWithoutComposing, answer_without_composing)
    api.add_exception_handler(NoPlaceFree, refused_a_place)
    api.add_exception_handler(HTTPException, http_exception_handler)
    api.add_exception_handler(RequestValidationError, request_validation_exception_handler)
    api.add_exception_handler(DBAPIError, database_error_handler(settings))
    api.add_exception_handler(PoolTimeoutError, pool_timeout_handler)
    api.add_exception_handler(Exception, unhandled_exception_handler)
    instrument_api(api, tracer_provider)
    return api


def create_app() -> FastAPI:
    """The uvicorn factory: `uvicorn --factory slate.api.main:create_app`."""
    initialize_logging()
    return create_api(get_settings(), initialize_tracing(), initialize_log_export(), otlp_log_exporters(timeout=RESEND_EXPORT_SECONDS))
