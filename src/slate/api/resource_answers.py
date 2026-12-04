"""The resource media type: which request asks for it, which routes serve it, and how a route answers it.

A route serving records answers `application/json` as it always has. It answers the resource
under `application/vnd.fleet.resource+json` when the request's `Accept` names that type at least
as high as plain JSON. The default answer never changes, because readers on older releases decode
it without checking a version, as api-design.md's rule on answers that no client version-checks
requires. `docs/records.md` gives each answer's shape.

A route serves the resource by `@serves_resource(<schema>)` under its router's decorator, and by
answering `shape.answer(<default answer>)` from its `AnswerShape`. The OpenAPI document then lists
both media types under the route's status.
"""

from collections.abc import AsyncIterator
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from typing import Any

from fastapi import Depends
from fastapi import FastAPI
from fastapi import Query
from fastapi.encoders import jsonable_encoder
from fastapi.openapi.models import Schema
from fastapi.routing import APIRoute
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel
from pydantic.json_schema import models_json_schema
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse

from slate.services.resources import resource_answer_chunks
from slate.services.resources import resource_bytes
from slate.services.resources import streams_records

RESOURCE_MEDIA_TYPE = 'application/vnd.fleet.resource+json'

# The media ranges that plain JSON answers, whose weight a request's resource type has to match.
JSON_RANGES = ('application/json', 'application/*', '*/*')

REF_TEMPLATE = '#/components/schemas/{model}'

# How many of a record's latest changes its resource carries. Only the resource media type reads it.
ChangesQuery = Annotated[
    int | None,
    Query(ge=0, description="Under the resource media type, this many of the record's latest changes as `status.changes`"),
]


@dataclass(frozen=True)
class ResourceAnswer:
    """What a route answers under the resource media type. `nullable` answers null where its default answer is null."""

    schema: type[BaseModel]
    nullable: bool = False


# Each handler serving the resource, and the answer it declares.
RESOURCE_ROUTES: dict[Callable[..., Any], ResourceAnswer] = {}


def serves_resource[F: Callable[..., Any]](schema: type[BaseModel], nullable: bool = False) -> Callable[[F], F]:
    """Declare that the handler answers `schema` under the resource media type, beside its default answer."""

    def declare(handler: F) -> F:
        RESOURCE_ROUTES[handler] = ResourceAnswer(schema, nullable)
        return handler

    return declare


def media_weights(accept: str) -> dict[str, float]:
    """Each media range the header names, with its `q`, as RFC 9110 § 12.5.1 reads it. A range with no `q` weighs 1."""
    weights: dict[str, float] = {}
    for part in accept.split(','):
        media_range, *parameters = (piece.strip() for piece in part.split(';'))
        if not media_range:
            continue
        weight = 1.0
        for parameter in parameters:
            name, _, value = parameter.partition('=')
            if name.strip().lower() == 'q':
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        weights[media_range.lower()] = max(weight, weights.get(media_range.lower(), 0.0))
    return weights


def asks_for_resource(accept: str | None) -> bool:
    """True where `Accept` names the resource type with a weight above 0 and at least plain JSON's."""
    if not accept:
        return False
    weights = media_weights(accept)
    resource = weights.get(RESOURCE_MEDIA_TYPE, 0.0)
    return resource > 0 and resource >= max((weights.get(json_range, 0.0) for json_range in JSON_RANGES), default=0.0)


@dataclass(frozen=True)
class AnswerShape:
    """The answer a request asked for: the route's default, or its resource where `asked`."""

    asked: bool
    declared: ResourceAnswer | None
    status_code: int

    def resource(self, resource: BaseModel | None) -> Response:
        """Answer a resource the handler composed, under the resource media type."""
        if self.declared is None:
            raise RuntimeError('this route declares no resource answer, so it serves none')
        if resource is not None and type(resource) is not self.declared.schema:
            raise TypeError(f'the route declares {self.declared.schema.__name__} and answered {type(resource).__name__}')
        body = b'null' if resource is None else resource_bytes(resource)
        return Response(body, status_code=self.status_code, media_type=RESOURCE_MEDIA_TYPE)

    def answer[T](self, default: T) -> T | Response:
        """`default` as the route has always answered it, or its resource where the request asked for one."""
        if not self.asked or self.declared is None:
            return default
        # Written whole before the handler returns, so the default answer is freed before a slow
        # reader is sent the body, and sent chunk by chunk, so the body is never joined.
        chunks = list(resource_answer_chunks(default, self.declared.schema))
        if streams_records(default):
            return StreamingResponse(sent(chunks), status_code=self.status_code, media_type=RESOURCE_MEDIA_TYPE)
        return Response(b''.join(chunks), status_code=self.status_code, media_type=RESOURCE_MEDIA_TYPE)


async def sent(chunks: list[bytes]) -> AsyncIterator[bytes]:
    """Each chunk in turn, letting go of each once it is sent."""
    while chunks:
        yield chunks.pop(0)


def answer_shape(request: Request) -> AnswerShape:
    route = request.scope.get('route')
    declared = RESOURCE_ROUTES.get(route.endpoint) if isinstance(route, APIRoute) else None
    status_code = (route.status_code if isinstance(route, APIRoute) else None) or 200
    return AnswerShape(asks_for_resource(request.headers.get('accept')), declared, status_code)


Shape = Annotated[AnswerShape, Depends(answer_shape)]


def add_resource_answers(document: dict[str, Any], app: FastAPI) -> None:
    """List each route's resource answer under its status, beside `application/json`, and publish each schema it names.

    A schema that the routes already publish under the same name must match, or a reference would
    point at a different shape.
    """
    served = []
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if isinstance(route, APIRoute) and route.endpoint in RESOURCE_ROUTES:
            served.append((route, context.path_format or route.path_format, RESOURCE_ROUTES[route.endpoint]))
    for route, path, declared in served:
        reference: dict[str, Any] = {'$ref': REF_TEMPLATE.format(model=declared.schema.__name__)}
        schema = {'anyOf': [reference, {'type': 'null'}]} if declared.nullable else reference
        for method in sorted(route.methods or ()):
            response = document['paths'][path][method.lower()]['responses'][str(route.status_code or 200)]
            response['content'][RESOURCE_MEDIA_TYPE] = {'schema': schema}
    published = document.setdefault('components', {}).setdefault('schemas', {})
    models = sorted({declared.schema for _, _, declared in served}, key=lambda model: model.__name__)
    _, generated = models_json_schema([(model, 'serialization') for model in models], ref_template=REF_TEMPLATE, by_alias=True)
    for name, definition in generated['$defs'].items():
        schema = jsonable_encoder(Schema.model_validate(definition), by_alias=True, exclude_none=True)
        if published.setdefault(name, schema) != schema:
            raise ValueError(f'the routes publish {name} in another shape than the resource answers name it')
