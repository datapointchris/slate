"""The resource media type: which request asks for it, which routes serve it, and how a route answers it.

A route that serves records answers its default answer under `application/json`. It answers the
resource under `application/vnd.fleet.resource+json` when the request's `Accept` names that type at
least as high as plain JSON. The resource media type never changes the default answer, because
readers on older releases decode it without checking a version, as api-design.md's rule on
answers that no client version-checks requires. `docs/records.md` gives each answer's shape.

A route serves the resource by `@serves_resource(<schema>)` under its router's decorator, and by
answering `shape.answer(<default answer>)` from its `AnswerShape`. The OpenAPI document then lists
both media types under the route's status.
"""

import json
from collections.abc import AsyncIterator
from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated
from typing import Any
from typing import Protocol
from typing import get_args
from typing import get_origin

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

from slate.services.resources import resource_answer
from slate.services.resources import resource_of

RESOURCE_MEDIA_TYPE = 'application/vnd.fleet.resource+json'

# The media ranges that plain JSON answers, whose weight a request's resource type has to match.
JSON_RANGES = ('application/json', 'application/*', '*/*')

REF_TEMPLATE = '#/components/schemas/{model}'

# The key of `request.state` that holds the request's field selection, which `field_selection.select_fields` sets.
SELECTION_STATE = 'field_selection'

# The header on every answer cut to `fields`, naming the paths it holds. An API older than `fields`
# answers whole and sends none, so a client tells the two apart.
FIELDS_HEADER = 'Slate-Fields'


class ResourcesCut(Protocol):
    """A request's field selection, as the resource answer cuts each resource it writes."""

    @property
    def canonical(self) -> str: ...

    def cut_resources(self, value: Any) -> Any: ...


def cut_headers(selection: ResourcesCut | None) -> dict[str, str] | None:
    """The header that marks an answer cut to `selection`, or None for a whole answer."""
    return None if selection is None else {FIELDS_HEADER: selection.canonical}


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


def media_parameter(accept: str | None, name: str) -> str | None:
    """The value of the parameter `name` on the resource type or plain JSON in `Accept`, the resource type's first.

    A client names which shape of each answer it reads this way, as slate's CLI names `spec`. A
    request with no `Accept`, or naming the parameter on neither type, reads as naming none.
    """
    found: dict[str, str] = {}
    for part in (accept or '').split(','):
        media_range, *parameters = (piece.strip() for piece in part.split(';'))
        for parameter in parameters:
            key, _, value = parameter.partition('=')
            if key.strip().lower() == name and value.strip():
                found.setdefault(media_range.lower(), value.strip().strip('"'))
    return found.get(RESOURCE_MEDIA_TYPE) or found.get('application/json')


def asks_for_resource(accept: str | None) -> bool:
    """True where `Accept` names the resource type with a weight above 0 and at least plain JSON's."""
    return asks_for(accept, RESOURCE_MEDIA_TYPE)


def asks_for(accept: str | None, media_type: str) -> bool:
    """True where `Accept` names `media_type` with a weight above 0 and at least plain JSON's."""
    if not accept:
        return False
    weights = media_weights(accept)
    asked = weights.get(media_type, 0.0)
    return asked > 0 and asked >= max((weights.get(json_range, 0.0) for json_range in JSON_RANGES), default=0.0)


@dataclass(frozen=True)
class AnswerShape:
    """The answer a request asked for: the route's default, or its resource where `asked`."""

    asked: bool
    declared: ResourceAnswer | None
    status_code: int
    selection: ResourcesCut | None = None

    def resource(self, resource: BaseModel | None) -> Response:
        """Answer a resource the handler composed, under the resource media type."""
        if self.declared is None:
            raise RuntimeError('this route declares no resource answer, so it serves none')
        if resource is not None and type(resource) is not self.declared.schema:
            raise TypeError(f'the route declares {self.declared.schema.__name__} and answered {type(resource).__name__}')
        body = b'null' if resource is None else resource_bytes(resource, self.selection)
        return Response(body, status_code=self.status_code, media_type=RESOURCE_MEDIA_TYPE, headers=cut_headers(self.selection))

    def answer[T](self, default: T, **beside: object) -> T | Response:
        """`default` unchanged, or its resource where the request asked for one.

        `beside` holds each field of a listed resource that the default answer lacks, such as a
        list's `feed_cursor`, by its attribute's name.
        """
        if not self.asked or self.declared is None:
            return default
        listed = listed_fields(self.declared.schema, beside)
        if listed is None:
            resource = resource_answer(default, self.declared.schema)
            body = b'null' if resource is None else resource_bytes(resource, self.selection)
            return Response(body, status_code=self.status_code, media_type=RESOURCE_MEDIA_TYPE, headers=cut_headers(self.selection))
        # Written whole before the handler returns, so the default answer is freed before a slow
        # reader is sent the body, and sent chunk by chunk, so the body is never joined.
        chunks = list(listed_chunks(default, listed, beside, self.selection))
        return StreamingResponse(
            sent(chunks), status_code=self.status_code, media_type=RESOURCE_MEDIA_TYPE, headers=cut_headers(self.selection)
        )


def resource_bytes(resource: BaseModel, selection: ResourcesCut | None = None) -> bytes:
    """The resource as its media type answers it, written straight to bytes, as `model_dump_json(by_alias=True)` writes it.

    A selection cuts each resource in it first, written as compactly.
    """
    if selection is None:
        return resource.__pydantic_serializer__.to_json(resource, by_alias=True)
    value = selection.cut_resources(resource.model_dump(mode='json', by_alias=True))
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


# How much of a listed answer is written before it is sent, so a list of thousands moves in tens of chunks.
CHUNK_BYTES = 256 * 1024


@dataclass(frozen=True)
class ListedField:
    """One field of an answer that lists records: the attribute it reads, its JSON key, and the type of each item.

    `item` is None for a field beside the lists, such as `feed_cursor`, which the handler passes in whole.
    """

    attribute: str
    key: str
    item: Any


def listed_fields(schema: type[BaseModel], beside: Collection[str] = ()) -> list[ListedField] | None:
    """Each field of `schema`, where each is a list or is named in `beside`, else None.

    An answer listing records, such as `{"items": [...]}` or the queue's two lists, is written one
    record at a time. A field the handler passes beside the lists, such as `feed_cursor`, is
    written whole. Any other answer is written whole.
    """
    fields = []
    for attribute, field in schema.model_fields.items():
        key = field.serialization_alias or field.alias or attribute
        if get_origin(field.annotation) is not list:
            if attribute not in beside:
                return None
            fields.append(ListedField(attribute, key, None))
            continue
        (item,) = get_args(field.annotation)
        if get_origin(item) is Annotated:
            item = get_args(item)[0]
        fields.append(ListedField(attribute, key, item))
    return fields if any(field.item is not None for field in fields) else None


def listed_chunks(
    default: object, listed: list[ListedField], beside: dict[str, object], selection: ResourcesCut | None = None
) -> Iterator[bytes]:
    """The listed answer as JSON, each list read from the default answer's attribute, or from the list it is.

    Each record's resource is built, written to bytes and dropped in turn, so no two resources are
    live at once. A field beside the lists is written from `beside`. The bytes come in chunks of
    about `CHUNK_BYTES`, and the caller decides how many it holds.
    """
    lists = [field for field in listed if field.item is not None]
    if isinstance(default, list) and len(lists) != 1:
        raise TypeError(f'a list answers one listed field, and the route declares {len(lists)}')
    yield b'{'
    for index, field in enumerate(listed):
        separator = (b',' if index else b'') + json.dumps(field.key).encode() + b':'
        if field.item is None:
            yield separator + json.dumps(jsonable_encoder(beside[field.attribute])).encode()
            continue
        rows = default if isinstance(default, list) else getattr(default, field.attribute)
        yield separator + b'['
        yield from comma_separated((listed_item(row, field.item) for row in rows), selection)
        yield b']'
    yield b'}'


def comma_separated(resources: Iterable[BaseModel], selection: ResourcesCut | None = None) -> Iterator[bytes]:
    """Each resource as JSON, comma-separated, in chunks of about `CHUNK_BYTES`."""
    chunk = bytearray()
    for index, resource in enumerate(resources):
        if index:
            chunk += b','
        chunk += resource_bytes(resource, selection)
        if len(chunk) >= CHUNK_BYTES:
            yield bytes(chunk)
            chunk.clear()
    if chunk:
        yield bytes(chunk)


def listed_item(row: BaseModel, declared: Any) -> BaseModel:
    """The row itself where its field lists the row's own type, as `IdeaResourceList.ended` does, else its resource."""
    if isinstance(declared, type) and isinstance(row, declared):
        return row
    return checked(resource_of(row), declared)


def checked(resource: BaseModel, declared: Any) -> BaseModel:
    if not isinstance(resource, declared):
        raise TypeError(f'the route declares items of {declared} and built {type(resource).__name__}')
    return resource


async def sent(chunks: list[bytes]) -> AsyncIterator[bytes]:
    """Each chunk in turn, letting go of each once it is sent."""
    while chunks:
        yield chunks.pop(0)


def answer_shape(request: Request) -> AnswerShape:
    route = request.scope.get('route')
    declared = RESOURCE_ROUTES.get(route.endpoint) if isinstance(route, APIRoute) else None
    status_code = (route.status_code if isinstance(route, APIRoute) else None) or 200
    selection = getattr(request.state, SELECTION_STATE, None)
    return AnswerShape(asks_for_resource(request.headers.get('accept')), declared, status_code, selection)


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
