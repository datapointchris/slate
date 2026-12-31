"""One line per request, logged once its response is sent or its handler raised.

It is plain ASGI middleware, so a handler raising past every exception handler still logs its 500
here before the server's error handler answers it. The line names the route's template, the query
string, the bytes of body sent, and the record, worklog and agent session the route named. A list
read's size depends on its query, so both are on the line to tell a large response from a slow one.
`client_spec` is the answer shape that the client names as `spec` on its `Accept`, and absent where
it names none, so the line counts the clients still reading an older shape. A request under
`/api/v1` adds `admission_wait_ms`, the milliseconds it waited for places under
`connection_admission`, a refused wait included.

A GET on a tagged route adds `read_answer`, how `conditional_reads` answered it, and
`read_version`, the tag it answered at. Grouped by version, the lines count the compositions
that each version took and the 304s that it sent.
"""

import time
import uuid

import structlog
from starlette.datastructures import Headers
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp
from starlette.types import Message
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from slate.api.conditional_reads import READ_ANSWER_STATE
from slate.api.conditional_reads import READ_TAG_STATE
from slate.api.connection_admission import ADMISSION_WAIT_STATE
from slate.api.resource_answers import media_parameter
from slate.tracing.named_work import open_named_work

logger = structlog.get_logger()

# Probes arrive every few seconds, so logging them would bury every other line.
UNLOGGED_PATHS = frozenset({'/health', '/ready'})


class RequestLoggingMiddleware:
    """Logs every request with its duration, under an `X-Request-ID` the audit trail also records."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        structlog.contextvars.clear_contextvars()
        request_id = Headers(scope=scope).get('x-request-id') or str(uuid.uuid4())[:8]
        structlog.contextvars.bind_contextvars(request_id=request_id)
        named = open_named_work()
        started = time.perf_counter()
        # A handler that raises sends nothing, and the server's error handler answers 500.
        status = 500
        response_bytes = 0

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_bytes
            if message['type'] == 'http.response.start':
                status = message['status']
                MutableHeaders(scope=message).append('X-Request-ID', request_id)
            elif message['type'] == 'http.response.body':
                response_bytes += len(message.get('body', b''))
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            if scope['path'] not in UNLOGGED_PATHS:
                log_request(scope, status, round((time.perf_counter() - started) * 1000, 2), response_bytes, named)


def log_request(scope: Scope, status: int, duration_ms: float, response_bytes: int, named: dict[str, str | int]) -> None:
    fields: dict[str, str | int | float] = {
        'method': scope['method'],
        'path': scope['path'],
        'status': status,
        'duration_ms': duration_ms,
        'response_bytes': response_bytes,
    }
    if query := scope.get('query_string', b'').decode('latin-1'):
        fields['query'] = query
    if client_spec := media_parameter(Headers(scope=scope).get('accept'), 'spec'):
        fields['client_spec'] = client_spec
    templates = getattr(scope['app'].state, 'route_templates', {})
    if (route := templates.get((scope['method'], scope.get('endpoint')))) is not None:
        fields['route'] = route
    fields.update(named)
    state = scope.get('state', {})
    if (answer := state.get(READ_ANSWER_STATE)) is not None:
        fields['read_answer'] = str(answer)
    if (tag := state.get(READ_TAG_STATE)) is not None:
        fields['read_version'] = str(tag)
    if (waited := state.get(ADMISSION_WAIT_STATE)) is not None:
        fields['admission_wait_ms'] = waited
    if status >= 500:
        logger.error('request_completed', **fields)
    elif status >= 400:
        logger.warning('request_completed', **fields)
    else:
        logger.info('request_completed', **fields)
