"""How the API answers an error, from an exception handler or a middleware alike.

Every error answers through `error_response`, so a field the body gains reaches every error.
`retry_later` is the 503 for a request that did nothing because the API was busy.
"""

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.utils import is_body_allowed_for_status_code
from starlette.responses import Response

# What a busy 503's `Retry-After` says, in seconds. The CLI pauses that long before it sends a read again.
RETRY_AFTER_SECONDS = 2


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


def retry_later(reason: str) -> Response:
    """A 503 whose message and `Retry-After` both tell the caller to try again in `RETRY_AFTER_SECONDS`."""
    message = f'{reason}; retry after {RETRY_AFTER_SECONDS} s'
    return error_response(HTTPStatus.SERVICE_UNAVAILABLE, message, {'Retry-After': str(RETRY_AFTER_SECONDS)})
