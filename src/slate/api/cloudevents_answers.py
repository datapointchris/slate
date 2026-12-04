"""The CloudEvents batch media type: which request asks for it, which route serves it, and how the document lists it.

A route serving events answers its default answer under `application/json`. It answers a JSON array
of CloudEvents under `application/cloudevents-batch+json`, the batched content mode of CloudEvents'
JSON format, when `Accept` names that type at least as high as plain JSON. The default answer never
changes with it, as api-design.md's rule on answers that no client version-checks requires.

A route serves events by `@serves_cloudevents(<event schema>)` under its router's decorator, and by
answering `cloudevents_answer(<events>)` where `AsksForCloudEvents` is true.
"""

from collections.abc import Callable
from collections.abc import Sequence
from typing import Annotated
from typing import Any

from fastapi import Depends
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.openapi.models import Schema
from fastapi.routing import APIRoute
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel
from pydantic.json_schema import models_json_schema
from starlette.requests import Request
from starlette.responses import Response

from slate.api.resource_answers import JSON_RANGES
from slate.api.resource_answers import REF_TEMPLATE
from slate.api.resource_answers import media_weights
from slate.api.resource_answers import resource_bytes

CLOUDEVENTS_BATCH_MEDIA_TYPE = 'application/cloudevents-batch+json'

# Each handler serving CloudEvents, and the schema of each event it answers.
CLOUDEVENTS_ROUTES: dict[Callable[..., Any], type[BaseModel]] = {}


def serves_cloudevents[F: Callable[..., Any]](event: type[BaseModel]) -> Callable[[F], F]:
    """Declare that the handler answers a batch of `event` under the CloudEvents batch media type, beside its default answer."""

    def declare(handler: F) -> F:
        CLOUDEVENTS_ROUTES[handler] = event
        return handler

    return declare


def asks_for_cloudevents(accept: str | None) -> bool:
    """True where `Accept` names the CloudEvents batch type with a weight above 0 and at least plain JSON's."""
    if not accept:
        return False
    weights = media_weights(accept)
    batch = weights.get(CLOUDEVENTS_BATCH_MEDIA_TYPE, 0.0)
    return batch > 0 and batch >= max((weights.get(json_range, 0.0) for json_range in JSON_RANGES), default=0.0)


def request_asks_for_cloudevents(request: Request) -> bool:
    return asks_for_cloudevents(request.headers.get('accept'))


AsksForCloudEvents = Annotated[bool, Depends(request_asks_for_cloudevents)]


def cloudevents_answer(events: Sequence[BaseModel], headers: dict[str, str]) -> Response:
    """The events as one JSON array under the CloudEvents batch media type, each written as its schema names it."""
    body = b'[' + b','.join(resource_bytes(event) for event in events) + b']'
    return Response(body, media_type=CLOUDEVENTS_BATCH_MEDIA_TYPE, headers=headers)


def add_cloudevents_answers(document: dict[str, Any], app: FastAPI) -> None:
    """List each route's batch under its status, beside `application/json`, and publish each event schema it names.

    A schema that the routes already publish under the same name must match, or a reference would
    point at a different shape.
    """
    served = []
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if isinstance(route, APIRoute) and route.endpoint in CLOUDEVENTS_ROUTES:
            served.append((route, context.path_format or route.path_format, CLOUDEVENTS_ROUTES[route.endpoint]))
    for route, path, event in served:
        batch = {'type': 'array', 'items': {'$ref': REF_TEMPLATE.format(model=event.__name__)}}
        for method in sorted(route.methods or ()):
            response = document['paths'][path][method.lower()]['responses'][str(route.status_code or 200)]
            response['content'][CLOUDEVENTS_BATCH_MEDIA_TYPE] = {'schema': batch}
    published = document.setdefault('components', {}).setdefault('schemas', {})
    events = sorted({event for _, _, event in served}, key=lambda model: model.__name__)
    _, generated = models_json_schema([(event, 'serialization') for event in events], ref_template=REF_TEMPLATE, by_alias=True)
    for name, definition in generated['$defs'].items():
        schema = jsonable_encoder(Schema.model_validate(definition), by_alias=True, exclude_none=True)
        if published.setdefault(name, schema) != schema:
            raise ValueError(f'the routes publish {name} in another shape than the CloudEvents answers name it')
