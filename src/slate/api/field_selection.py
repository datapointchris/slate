"""What a read's `fields` selects: resource paths, slate's field groups and named field sets, and what each path needs composed.

`fields` is a comma-separated list. Each item is a dotted path such as `spec.title`, a field
group that `FIELD_GROUPS` publishes such as `RecordParts`, or a set from `SETS` such as
`header`. A set may name another set. A path names a key of the answer and the keys inside it,
through each nested object and each list's items. A route that serves the resource media type
cuts each resource in its answer to the selected paths under that type, and keeps every key the
resource shape requires, in each resource it embeds too. Every other route cuts its default
answer under `SELECTED_FIELDS_MEDIA_TYPE`. Plain JSON answers whole on either, so it keeps the
one schema its OpenAPI entry declares. Each cut answer names its paths in `FIELDS_HEADER`. An
unknown item answers 422 with code `unknown_field`. `docs/records.md` gives the shape of each
answer.

Each kind's `FieldSpace` declares what each of its paths needs, and `PATHS` spells that out for
every path. A `status` key that no space declares needs every derivation, so a key added
without a declaration composes whole. A composer runs only what `Selection.needs` holds. A route
that has to compose a derivation whatever its caller selects, such as a list sorted by
readiness, names it in `always`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from functools import cache
from pathlib import Path
from types import NoneType
from types import UnionType
from typing import Annotated
from typing import Any
from typing import Literal
from typing import Union
from typing import get_args
from typing import get_origin

from fastapi import Depends
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from fastapi.routing import APIRoute
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel
from pydantic import RootModel
from pydantic import TypeAdapter
from starlette.requests import Request
from starlette.responses import Response

from slate import schemas
from slate.api import API_PREFIX
from slate.api.openapi_field_groups import FIELD_GROUPS
from slate.api.resource_answers import FIELDS_HEADER
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.api.resource_answers import SELECTION_STATE
from slate.api.resource_answers import asks_for
from slate.api.resource_answers import asks_for_resource
from slate.api.resource_answers import cut_headers
from slate.schemas import resource as shape
from slate.schemas.record_parts import RecordParts
from slate.schemas.vocabulary import FieldGroup
from slate.schemas.vocabulary import FieldKind
from slate.schemas.vocabulary import FieldPath
from slate.schemas.vocabulary import FieldSet
from slate.schemas.vocabulary import FieldVocabulary
from slate.schemas.vocabulary import RouteTakingFields
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.read_derivations import Derivation

NOTHING: frozenset[Derivation] = frozenset()

# A selected path keeps its value whole, or the keys a deeper path names inside it.
type SelectedTree = Literal[True] | dict[str, SelectedTree]
WHOLE: Literal[True] = True

# The fleet library's resource shape, whose `required` lists are the keys every cut resource keeps.
SHAPE_COPY = json.loads((Path(shape.__file__).parent / 'fleet_library_copies' / 'resource-shape-schema.json').read_text())
REQUIRED_KEYS: tuple[str, ...] = tuple(SHAPE_COPY['required'])
REQUIRED_METADATA_KEYS: tuple[str, ...] = tuple(SHAPE_COPY['properties']['metadata']['required'])
SECTIONS = ('metadata', 'spec', 'status')
# The status key naming the retired number that led a read to its record, which every cut keeps where it is set.
ASKED_AS = 'asked_as'

# The media type under which a route with only a default answer answers it cut, where `Accept` names it.
SELECTED_FIELDS_MEDIA_TYPE = 'application/vnd.slate.selected-fields+json'


# --- reading what a model answers


def field_key(name: str, info: Any) -> str:
    """The key a field answers under, its alias where it has one."""
    return info.serialization_alias or info.alias or name


def held_types(annotation: Any) -> list[Any]:
    """What a field's value holds: each model or other type, through optionals, annotations, lists and root models."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return held_types(get_args(annotation)[0])
    if origin in (Union, UnionType):
        return [held for arg in get_args(annotation) if arg is not NoneType for held in held_types(arg)]
    if origin is list:
        return held_types(get_args(annotation)[0])
    if origin is dict:
        return [dict]
    if annotation is NoneType:
        return []
    if isinstance(annotation, type) and issubclass(annotation, RootModel):
        return held_types(annotation.model_fields['root'].annotation)
    return [annotation]


def model_keys(model: type[BaseModel]) -> dict[str, list[Any]]:
    """Each key the model answers, and what its value holds."""
    return {field_key(name, info): held_types(info.annotation) for name, info in model.model_fields.items()}


def resolves(held: Iterable[Any], segments: list[str]) -> bool:
    """Whether the path's segments name keys inside a value holding `held`. Any key of a mapping resolves."""
    if not segments:
        return True
    for each in held:
        if each is dict:
            return True
        if isinstance(each, type) and issubclass(each, BaseModel):
            inner = model_keys(each).get(segments[0])
            if inner is not None and resolves(inner, segments[1:]):
                return True
    return False


# A field group whose keys a resource carries under a model of its own, rather than through the group's class.
GROUP_MIRRORS: dict[type[BaseModel], type[BaseModel]] = {RecordParts: shape.RecordPartsStatus}

# How deep a field group is looked for inside an answer. Every group sits within three objects of its answer's root.
GROUP_DEPTH = 3


def carries_group(model: type[BaseModel], group: type[BaseModel]) -> bool:
    mirror = GROUP_MIRRORS.get(group)
    return issubclass(model, group) or (mirror is not None and issubclass(model, mirror))


def group_places(model: type[BaseModel], group: type[BaseModel], prefix: str = '', depth: int = 0) -> Iterator[str]:
    """Each path at which `model`'s answer carries `group`'s keys, through nested objects but into no resource it embeds."""
    if carries_group(model, group):
        yield prefix
        return
    if depth >= GROUP_DEPTH:
        return
    for key, held in model_keys(model).items():
        for each in held:
            if isinstance(each, type) and issubclass(each, BaseModel) and not issubclass(each, shape.ResourceEnvelope):
                yield from group_places(each, group, f'{prefix}{key}.', depth + 1)


# --- the field spaces each route selects in


@dataclass(frozen=True)
class FieldSpace:
    """What a route's paths name keys of: a resource kind's, or a default answer's, and what each path needs composed.

    `needs` names a path and the derivations it needs. A path under one names that one's needs.
    A resource's `spec` and `metadata` are stored, so their paths need nothing. Every other path
    needs `others`, which is every derivation unless the space says less.
    """

    name: str
    model: type[BaseModel]
    needs: Mapping[str, frozenset[Derivation]] = field(default_factory=dict)
    others: frozenset[Derivation] = EVERY_DERIVATION
    resource: bool = True

    def __post_init__(self) -> None:
        if unknown := [path for path in self.needs if not self.resolves(path)]:
            raise ValueError(f'{self.name} declares what {", ".join(unknown)} needs, and its answer has no such key')

    def roots(self) -> list[Any]:
        return [self.model]

    def resolves(self, path: str) -> bool:
        return resolves(self.roots(), path.split('.'))

    def paths(self) -> list[str]:
        """Each path the space lists: a resource's keys under its sections, or a default answer's top keys."""
        if not self.resource:
            return list(model_keys(self.model))
        keys = model_keys(self.model)
        return [f'{section}.{key}' for section in SECTIONS for model in keys[section] for key in model_keys(model)]

    def needs_of(self, path: str) -> frozenset[Derivation]:
        """What reading `path` composes: the needs of the declared path it sits under, or of every declared path under it."""
        segments = path.split('.')
        for end in range(len(segments), 0, -1):
            declared = self.needs.get('.'.join(segments[:end]))
            if declared is not None:
                return declared
        if self.resource and segments[0] in ('spec', 'metadata'):
            return NOTHING
        listed = [listed for listed in self.paths() if listed.startswith(path + '.')]
        if listed:
            return frozenset().union(*(self.needs_of(each) for each in listed))
        return self.others

    def group_paths(self, group: type[BaseModel]) -> list[str]:
        places = group_places(self.model, group)
        return [f'{place}{key}' for place in places for key in model_keys(group)]


def each_path(paths: Iterable[str], needs: frozenset[Derivation]) -> dict[str, frozenset[Derivation]]:
    return dict.fromkeys(paths, needs)


SCORED = frozenset({Derivation.SCORE})
# Each key that a record's status carries from its score, beside its own placed score, which is a column.
SCORE_KEYS = [f'status.{key}' for key in model_keys(schemas.ScoreStanding) if key != 'placed_score'] + ['status.score']
PARTS_KEYS = [f'status.{key}' for key in model_keys(shape.RecordPartsStatus)]
PARTS = frozenset({Derivation.PARTS})


def stored(*keys: str) -> dict[str, frozenset[Derivation]]:
    """Each `status` key that the record's row or a plain join answers, so reading it composes nothing."""
    return each_path([f'status.{key}' for key in keys], NOTHING)


ONE_RECORD_READS = (
    each_path(SCORE_KEYS, SCORED)
    | each_path(PARTS_KEYS, PARTS)
    | {
        'status.estimate': frozenset({Derivation.ESTIMATE}),
        'status.changes': frozenset({Derivation.CHANGES}),
        'status.children': frozenset({Derivation.PULL_REQUESTS}),
    }
    | stored('placed_score', 'state', 'id', 'rank', 'pinned_ts', 'pinned_by', 'pinned_session', 'claim', 'asked_as')
)

# What an issue's read measures from readiness: its Ready condition, and each field that the open graph decides.
READINESS_KEYS = [
    'status.conditions',
    'status.blocked_by',
    'status.merge_held_by',
    'status.open_child_count',
    'status.is_blocked',
    'status.is_ready',
    'status.is_autofixable',
]

ISSUE = FieldSpace(
    'issue',
    shape.IssueResource,
    ONE_RECORD_READS
    | each_path(READINESS_KEYS, frozenset({Derivation.READINESS}))
    | stored(
        'state_reason',
        'pinned_via',
        'last_check',
        'check_request',
        'effective_tags',
        'pursuits',
        'blocks',
        'initiative_waits_on',
        'waiting_initiatives',
        'child_count',
        'comment_count',
        'landing',
        'estimate_id',
        'closed_ts',
        'closed_by',
        'child_issues',
    ),
)
INITIATIVE = FieldSpace(
    'initiative',
    shape.InitiativeResource,
    ONE_RECORD_READS
    | {'status.issues': frozenset({Derivation.ISSUES, Derivation.SCORE})}
    | stored(
        'state_reason',
        'conditions',
        'closed_ts',
        'issue_count',
        'open_count',
        'completed_count',
        'canceled_count',
        'repos',
        'last_check',
        'check_request',
        'waiting_initiatives',
        'is_ready',
        'steps',
        'stage',
    ),
)
IDEA = FieldSpace('idea', shape.IdeaResource, ONE_RECORD_READS | stored('conditions', 'became', 'size'))
PURSUIT = FieldSpace(
    'pursuit',
    shape.PursuitResource,
    each_path(PARTS_KEYS, PARTS)
    | {
        'status.changes': frozenset({Derivation.CHANGES}),
        'status.initiatives': frozenset({Derivation.INITIATIVES, Derivation.SCORE}),
    }
    | stored('state', 'state_reason', 'conditions', 'id', 'closed_ts', 'ideas', 'issues', 'roadmap', 'asked_as'),
)
WORKLOG = FieldSpace(
    'worklog',
    shape.WorklogResource,
    each_path(['status.amounts', 'status.spans'], frozenset({Derivation.SPEND}))
    | stored(
        'state',
        'stage',
        'conditions',
        'sequence',
        'former_names',
        'opened_by',
        'follows',
        'ended_ts',
        'outcome',
        'ended_by',
        'held_until',
        'claim',
        'waits',
        'links',
        'document_versions',
        'children',
    ),
)

# Each resource kind, by the name its `kind` answers.
KINDS: dict[str, FieldSpace] = {space.name: space for space in (ISSUE, INITIATIVE, IDEA, PURSUIT, WORKLOG)}
RECORD_KINDS = (ISSUE, INITIATIVE, IDEA, PURSUIT)

# Each path every resource kind answers under its sections, and what each one needs composed.
PATHS: dict[str, dict[str, frozenset[Derivation]]] = {
    space.name: {path: space.needs_of(path) for path in space.paths()} for space in KINDS.values()
}

# Each field group by the name the OpenAPI document publishes it under, with its keys.
GROUPS: dict[str, list[str]] = {group.__name__: list(model_keys(group)) for group in FIELD_GROUPS}
GROUP_CLASSES: dict[str, type[BaseModel]] = {group.__name__: group for group in FIELD_GROUPS}

# The reads that callers make most, by name. A member names a path, a group or another set.
SETS: dict[str, list[str]] = {
    'header': ['spec.title', 'status.state', 'status.conditions', 'status.claim', 'metadata.owners'],
    'header-and-description': ['header', 'spec.description', 'spec.acceptance', 'spec.footprint'],
}


def answer_space(model: type[BaseModel], needs: Mapping[str, frozenset[Derivation]] | None = None) -> FieldSpace:
    """A default answer's space. With no `needs`, every path needs every derivation, so a selection composes it whole.

    With `needs`, each key it leaves out needs the spend alone, the one derivation such a route narrows.
    """
    if needs is None:
        return FieldSpace(model.__name__, model, {}, EVERY_DERIVATION, resource=False)
    return FieldSpace(model.__name__, model, needs, frozenset({Derivation.SPEND}), resource=False)


# --- a selection, as parsed from one request


@dataclass(frozen=True)
class Selection:
    """The paths a request selects, sets and groups spelled out, and what composing them needs."""

    paths: tuple[str, ...]
    needs: frozenset[Derivation]

    @property
    def canonical(self) -> str:
        return ','.join(self.paths)

    def tree(self) -> SelectedTree:
        tree: dict[str, Any] = {}
        for path in self.paths:
            node = tree
            *parents, last = path.split('.')
            for segment in parents:
                child = node.setdefault(segment, {})
                if child is WHOLE:
                    break
                node = child
            else:
                node[last] = WHOLE
        return tree

    def cut_resources(self, value: Any) -> Any:
        """`value` with each resource it holds cut to the selection, as a resource route answers it."""
        return cut_resources(value, self.tree())

    def cut_answer(self, value: Any) -> Any:
        """A default answer cut to the selection, each list's items alike."""
        return cut(value, self.tree())


def refused(message: str, item: str, code: str = 'unknown_field') -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail={'message': message, 'code': code, 'field': item})


def what_spaces_take(spaces: Sequence[FieldSpace]) -> str:
    """Each path, group and set the spaces take, as the refusal of an unknown one lists them."""
    paths = sorted({path for space in spaces for path in space.paths()})
    groups = sorted(name for name, group in GROUP_CLASSES.items() if any(space.group_paths(group) for space in spaces))
    sets = sorted(name for name in SETS if set_paths(spaces, name))
    named = f'paths {", ".join(paths)}'
    if groups:
        named += f'; groups {", ".join(groups)}'
    if sets:
        named += f'; sets {", ".join(sets)}'
    return named


def set_paths(spaces: Sequence[FieldSpace], name: str, seen: frozenset[str] = frozenset()) -> list[str]:
    """The paths a set names that one of the spaces answers. A set's members that no space answers are left out."""
    paths: list[str] = []
    for member in SETS[name]:
        if member in SETS and member not in seen:
            paths += set_paths(spaces, member, seen | {name})
        elif member in GROUP_CLASSES:
            paths += [path for space in spaces for path in space.group_paths(GROUP_CLASSES[member])]
        elif any(space.resolves(member) for space in spaces):
            paths.append(member)
    return paths


def parse_fields(spaces: Sequence[FieldSpace], raw: str, changes: int | None, always: frozenset[Derivation] = NOTHING) -> Selection:
    """The selection `raw` names, refusing any item that none of the spaces answers.

    `changes` is the count a read of one record asks for, which selects `status.changes`.
    """
    items = [item.strip() for item in raw.split(',') if item.strip()]
    if not items:
        raise refused(f'fields names nothing. It takes {what_spaces_take(spaces)}', raw)
    paths: list[str] = []
    for item in items:
        if item in SETS:
            named = set_paths(spaces, item)
        elif item in GROUP_CLASSES:
            named = [path for space in spaces for path in space.group_paths(GROUP_CLASSES[item])]
        else:
            named = [item] if any(space.resolves(item) for space in spaces) else []
        if not named:
            raise refused(f'{item!r} names no field this route answers. It takes {what_spaces_take(spaces)}', item)
        paths += named
    if changes:
        paths.append('status.changes')
    elif 'status.changes' in paths:
        raise refused('status.changes takes its count from changes=<n>, such as changes=5', 'status.changes', 'changes_count_required')
    ordered = tuple(dict.fromkeys(paths))
    needs = frozenset().union(always, *(space.needs_of(path) for space in spaces for path in ordered if space.resolves(path)))
    return Selection(ordered, needs)


# --- cutting an answer to its selection


def cut(value: Any, tree: SelectedTree | None) -> Any:
    """`value` with only the keys `tree` names. A resource inside it keeps the keys the shape requires, so it still says which it is."""
    if tree is None or tree is WHOLE or value is None:
        return value
    if isinstance(value, list):
        return [cut(item, tree) for item in value]
    if is_resource(value):
        return cut_resource(value, tree)
    if isinstance(value, dict):
        return {key: cut(item, tree[key]) for key, item in value.items() if key in tree}
    return value


def is_resource(value: Any) -> bool:
    return isinstance(value, dict) and all(key in value for key in REQUIRED_KEYS)


def cut_resource(resource: dict[str, Any], tree: SelectedTree) -> dict[str, Any]:
    """The resource with its required keys, and with only the selected keys in each section.

    A set `status.asked_as` stays too, because without it a reader cannot tell which retired number led to the record.
    """
    if tree is WHOLE:
        return resource
    kept: dict[str, Any] = {}
    for key, value in resource.items():
        if key not in SECTIONS:
            kept[key] = value
            continue
        selected = tree.get(key)
        section = cut(value, selected) if selected is not None else {}
        if key == 'metadata' and selected is not WHOLE:
            section = {required: value[required] for required in REQUIRED_METADATA_KEYS if required in value} | section
        if key == 'status' and selected is not WHOLE and value.get(ASKED_AS) is not None:
            section = section | {ASKED_AS: value[ASKED_AS]}
        kept[key] = section
    return kept


def cut_resources(value: Any, tree: SelectedTree) -> Any:
    """`value` with each resource inside it cut, wherever it sits: the answer itself, a list's items, or a row's `resource`."""
    if is_resource(value):
        return cut_resource(value, tree)
    if isinstance(value, list):
        return [cut_resources(item, tree) for item in value]
    if isinstance(value, dict):
        return {key: cut_resources(item, tree) for key, item in value.items()}
    return value


# --- which routes take `fields`, and the selection each request names


@dataclass(frozen=True)
class FieldRoute:
    """What a route's `fields` selects in, whether it cuts the resource or the default answer, and what it composes whatever is selected."""

    spaces: tuple[FieldSpace, ...]
    resource: bool
    always: frozenset[Derivation] = NOTHING


# Each handler that takes `fields`, and what its `fields` selects in.
FIELD_ROUTES: dict[Callable[..., Any], FieldRoute] = {}


def selects_resource_fields[F: Callable[..., Any]](*spaces: FieldSpace, always: Collection[Derivation] = ()) -> Callable[[F], F]:
    """Declare that the handler's `fields` cuts each resource of these kinds that it answers under the resource media type."""
    declared = FieldRoute(spaces, resource=True, always=frozenset(always))

    def declare(handler: F) -> F:
        FIELD_ROUTES[handler] = declared
        return handler

    return declare


def selects_answer_fields[F: Callable[..., Any]](space: FieldSpace) -> Callable[[F], F]:
    """Declare that the handler's `fields` cuts its default answer, which is its only answer."""
    declared = FieldRoute((space,), resource=False, always=NOTHING)

    def declare(handler: F) -> F:
        FIELD_ROUTES[handler] = declared
        return handler

    return declare


def field_route(request: Request) -> FieldRoute | None:
    route = request.scope.get('route')
    return FIELD_ROUTES.get(route.endpoint) if isinstance(route, APIRoute) else None


def requested_changes(request: Request) -> int | None:
    raw = request.query_params.get('changes')
    return int(raw) if raw is not None and raw.isdecimal() else None


def selection_of(request: Request) -> Selection | None:
    """The request's selection, or None where it reads the whole answer: it names no `fields`, or it asks for plain JSON.

    A route that takes no `fields` reads its whole answer whatever the query names. A cut answer
    goes out under the resource media type or `SELECTED_FIELDS_MEDIA_TYPE`, so `application/json`
    keeps the one schema its OpenAPI entry declares. An unknown item is refused under either.
    """
    declared = field_route(request)
    raw = request.query_params.get('fields')
    if declared is None or raw is None:
        return None
    selection = parse_fields(declared.spaces, raw, requested_changes(request) if declared.resource else None, declared.always)
    accept = request.headers.get('accept')
    cuts = asks_for_resource(accept) if declared.resource else asks_for(accept, SELECTED_FIELDS_MEDIA_TYPE)
    return selection if cuts else None


def select_fields(request: Request) -> None:
    """Parse the request's `fields` once, before its version is read, so a 304 and the answer read the same selection."""
    setattr(request.state, SELECTION_STATE, selection_of(request))


FIELDS_DESCRIPTION = (
    'The fields to answer, comma-separated: paths such as `spec.title`, field groups such as `RecordParts`, '
    'and named sets such as `header`. A route serving the resource media type cuts each resource under it, keeping the '
    f'keys the resource shape requires. Every other route cuts its answer under `{SELECTED_FIELDS_MEDIA_TYPE}`. '
    f'Plain JSON answers whole, and each cut answer names its paths in `{FIELDS_HEADER}`. '
    "`GET /vocabulary`'s `fields` lists what each route takes"
)


@dataclass(frozen=True)
class FieldSelection:
    """A handler's view of its request's selection: what it needs composed, and the default answer cut to it."""

    selection: Selection | None
    answer_type: Any

    @property
    def needs(self) -> frozenset[Derivation]:
        return EVERY_DERIVATION if self.selection is None else self.selection.needs

    def selects(self, path: str) -> bool:
        """True where the request cut its answer to `path`, a path under it, or a section above it.

        A route that composes a part only when asked reads this rather than `needs`, which its
        `always` fills whatever the request selects.
        """
        if self.selection is None:
            return False
        return any(
            path == selected or path.startswith(selected + '.') or selected.startswith(path + '.') for selected in self.selection.paths
        )

    def answer[T](self, default: T, headers_from: Response | None = None) -> T | Response:
        """`default` unchanged, or cut to the selection, for a route whose default answer is its only answer.

        A cut answer is a response of its own, so it carries each header the handler set on `headers_from`.
        """
        if self.selection is None:
            return default
        adapter = answer_adapter(self.answer_type)
        value = adapter.dump_python(adapter.validate_python(default, from_attributes=True), mode='json', by_alias=True)
        body = json.dumps(self.selection.cut_answer(value), ensure_ascii=False, separators=(',', ':')).encode()
        cut_answer = Response(body, media_type=SELECTED_FIELDS_MEDIA_TYPE, headers=cut_headers(self.selection))
        if headers_from is not None:
            for name, header in headers_from.headers.items():
                if name.lower() not in ('content-length', 'content-type'):
                    cut_answer.headers[name] = header
        return cut_answer


@cache
def answer_adapter(answer_type: Any) -> TypeAdapter[Any]:
    return TypeAdapter(answer_type)


def selected_fields(
    request: Request, fields: Annotated[str | None, Query(description=FIELDS_DESCRIPTION, min_length=1)] = None
) -> FieldSelection:
    del fields
    route = request.scope.get('route')
    answer_type = route.response_model if isinstance(route, APIRoute) else None
    return FieldSelection(getattr(request.state, SELECTION_STATE, None), answer_type)


Fields = Annotated[FieldSelection, Depends(selected_fields)]


def add_selected_field_answers(document: dict[str, Any], app: FastAPI) -> None:
    """List each route's cut default answer under its media type, beside `application/json`.

    A cut answer holds only the keys selected, so its schema requires none of them. `FIELDS_HEADER`
    goes undeclared, as `ETag` does: a declared header turns each generated server's answer type
    into a struct, which every fake built on it would have to follow.
    """
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if not isinstance(route, APIRoute) or (declared := FIELD_ROUTES.get(route.endpoint)) is None or declared.resource:
            continue
        response = document['paths'][context.path_format or route.path_format]['get']['responses'][str(route.status_code or 200)]
        cut_object = {
            'type': 'object',
            'description': f'The default answer, holding only the selected keys, as `{FIELDS_HEADER}` names them',
        }
        listed = get_origin(route.response_model) is list
        response['content'][SELECTED_FIELDS_MEDIA_TYPE] = {'schema': {'type': 'array', 'items': cut_object} if listed else cut_object}


# --- what `GET /vocabulary` serves of `fields`


def space_paths(space: FieldSpace) -> list[FieldPath]:
    return [FieldPath(path=path, needs=sorted(space.needs_of(path))) for path in space.paths()]


def field_vocabulary(templates: Mapping[tuple[str, Callable[..., Any]], str]) -> FieldVocabulary:
    """Each kind's paths, the groups and sets, and each route that takes `fields`, by its path under `API_PREFIX`."""
    routes = sorted(
        (
            RouteTakingFields(
                route=template.removeprefix(API_PREFIX),
                cuts='resource' if declared.resource else 'answer',
                media_type=RESOURCE_MEDIA_TYPE if declared.resource else SELECTED_FIELDS_MEDIA_TYPE,
                kinds=[s.name for s in declared.spaces],
            )
            for (method, handler), template in templates.items()
            if method == 'GET' and (declared := FIELD_ROUTES.get(handler)) is not None
        ),
        key=lambda route: route.route,
    )
    spaces = {space.name: space for declared in FIELD_ROUTES.values() for space in declared.spaces}
    return FieldVocabulary(
        kinds=[FieldKind(kind=name, paths=space_paths(spaces[name])) for name in sorted(spaces)],
        groups=[FieldGroup(name=name, keys=keys) for name, keys in GROUPS.items()],
        sets=[FieldSet(name=name, members=members) for name, members in SETS.items()],
        routes=routes,
    )
