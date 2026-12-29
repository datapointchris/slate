"""Each record and worklog as a resource, under `application/vnd.fleet.resource+json`, read from the synthetic records.

The resource carries every key of the record's default answer at one path, and its conditions
agree with the flags the default answer derives. The answers' table is written to
`testdata/resource-answers.json`, which client/'s suite decodes with the generated types.
"""

import json
import re
from collections.abc import Iterator
from itertools import chain
from pathlib import Path
from typing import Any

import pytest
from fastapi import status
from jsonschema import Draft202012Validator
from sqlalchemy.orm import Session

from slate.api import API_PREFIX
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.api.resource_answers import RESOURCE_ROUTES
from tests.test_data.synthetic_records import HOLDER
from tests.test_data.synthetic_records import SyntheticRecords
from tests.test_data.synthetic_records import write_synthetic_records
from tests.util import break_batch_composers_on
from tests.util import show_status_and_response

COPIES = Path(__file__).parents[2] / 'src' / 'slate' / 'schemas' / 'fleet_library_copies'
SHAPE = Draft202012Validator(json.loads((COPIES / 'resource-shape-schema.json').read_text()))
CONDITION_TYPES_SCHEMA: dict[str, Any] = json.loads((COPIES / 'resource-condition-types-schema.json').read_text())
CONDITION_TYPES = Draft202012Validator(CONDITION_TYPES_SCHEMA)
COLLECTIONS = Draft202012Validator(json.loads((COPIES / 'service-resource-collections-schema.json').read_text()))
SLATE_KINDS = {'idea', 'initiative', 'issue', 'pursuit', 'worklog'}
IDENTIFIERS = Draft202012Validator(json.loads((COPIES / 'identifiers-shared-across-stores-schema.json').read_text()))
ANSWERS_DOCUMENT = Path(__file__).parent / 'testdata' / 'resource-answers.json'

RESOURCE = {'Accept': RESOURCE_MEDIA_TYPE}
# The `Accept` headers that each still answer `application/json`, the first being none at all.
PLAIN_JSON: list[dict[str, str]] = [
    {},
    {'Accept': 'application/json'},
    {'Accept': '*/*'},
    {'Accept': f'application/json, {RESOURCE_MEDIA_TYPE};q=0.5'},
]

# Each key of a record's default answer whose resource path is not `spec.<key>` or `status.<key>`.
RENAMED: dict[str, str] = {
    'number': 'name',
    'kind': 'kind',
    'status': 'status.state',
    'status_reason': 'status.state_reason',
    'created_ts': 'metadata.created',
    'updated_ts': 'metadata.updated',
    'flow_id': 'metadata.identifiers.flow',
}
RENAMED_BY_KIND: dict[str, dict[str, str]] = {
    'issue': {'children': 'status.child_issues'},
    'initiative': {'name': 'spec.title'},
    'pursuit': {'name': 'spec.title', 'initiatives': 'status.initiatives', 'initiative_rows': 'status.initiatives'},
    'worklog': {'name': 'name', 'started_ts': 'metadata.created', 'record_number': 'metadata.identifiers.slate-record'},
}
# Each key of a read's score that its status carries flat, by the status key, so `status.score` leaves it out.
SCORE_CARRIED_FLAT: dict[str, str] = {
    'benefit_per_week': 'benefit_per_week',
    'benefit_unit': 'benefit_unit',
    'cost': 'cost',
    'cost_basis': 'cost_basis',
    'effective_score': 'effective_score',
    'effective_band': 'effective_band',
    'placed_score': 'placed_score',
    'inherited_from': 'score_inherited_from',
}
# What a resource derives from the keys it carries, so a list item may hold it beside the default list item's fields.
DERIVED = {
    'kind',
    'schema_version',
    'status.state',
    'status.conditions',
    'status.children',
    'metadata.owners',
    'metadata.relations',
    'metadata.identifiers.slate-record',
    'metadata.identifiers.slate-worklog',
    'metadata.identifiers.repo',
}


def ok(response, code=status.HTTP_200_OK) -> Any:
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def resource_read(client, url: str, code=status.HTTP_200_OK) -> Any:
    response = client.get(url, headers=RESOURCE)
    assert response.headers['content-type'] == RESOURCE_MEDIA_TYPE, show_status_and_response(response)
    return ok(response, code)


@pytest.fixture
def synthetic(txn_api_logged_in) -> tuple[Any, Session, SyntheticRecords]:
    client, session = txn_api_logged_in
    return client, session, write_synthetic_records(session, scale=2)


def resources_in(answer: Any) -> Iterator[dict[str, Any]]:
    """Each resource the answer holds, at any depth, by the `schema_version` every resource carries."""
    match answer:
        case {'schema_version': _}:
            yield answer
            yield from resources_in(answer['status'])
        case dict():
            for value in answer.values():
                yield from resources_in(value)
        case list():
            for value in answer:
                yield from resources_in(value)


def invalid(validator: Draft202012Validator, document: Any) -> list[str]:
    return [f'{"/".join(map(str, error.absolute_path))}: {error.message}' for error in validator.iter_errors(document)]


def by_type(resource: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {condition['type']: condition for condition in resource['status']['conditions']}


def number_of(name: str) -> int:
    return int(name.rsplit('/', 1)[1])


def numbers_in(message: str) -> set[int]:
    return {int(number) for number in re.findall(r'\d+', message)}


def test_ready_follows_is_ready_and_names_each_blocker(synthetic):
    client, _, records = synthetic
    listed = {issue['number']: issue for issue in ok(client.get('/issues', params={'status': 'all'}))}
    resources = {number_of(item['name']): item for item in resource_read(client, '/issues?status=all')['items']}
    for reason, numbers in records.ready.items():
        for number in numbers:
            ready, issue = by_type(resources[number])['Ready'], listed[number]
            assert (ready['reason'], ready['status'] == 'True') == (reason, issue['is_ready']), (number, ready, issue['is_ready'])
            direct = {blocker['number'] for blocker in issue['blocked_by'] if blocker['through_initiative'] is None}
            if reason == 'DependencyOpen':
                assert numbers_in(ready['message']) == direct
            if reason == 'InitiativeWaits':
                (blocker,) = issue['blocked_by']
                assert numbers_in(ready['message']) == {blocker['through_initiative'], blocker['number']}
    for number in records.merge_held:
        assert by_type(resources[number])['Ready']['reason'] == 'NothingBlocks'
        assert listed[number]['merge_held_by'], number
    for number in records.waiting_on_person:
        assert by_type(resources[number])['NeedsPerson']['reason'] == 'ClaimWaitsOnPerson'
    for number in records.expired_claims:
        held = by_type(resources[number])['Held']
        assert held['reason'] == 'NoClaim'
        assert HOLDER in held['message']


def test_the_cross_kind_list_and_a_read_of_one_derive_the_same_conditions(synthetic):
    client, _, records = synthetic
    listed = {number_of(item['name']): item for item in resource_read(client, '/records?limit=1000')['items']}
    for number in [*records.issues, *records.initiatives, *records.ideas]:
        read = resource_read(client, f'/records/{number}')
        assert listed[number]['status']['conditions'] == read['status']['conditions'], number


def test_every_resource_validates_against_the_library_shape_and_carries_each_condition_reason(synthetic):
    client, _, records = synthetic
    worklog = '{}.{}'.format(*records.worklogs[0])
    answers = [
        *(resource_read(client, f'/records/{number}?changes=3') for number in [*records.issues, *records.initiatives, *records.ideas]),
        *(resource_read(client, f'/records/{number}') for number in records.pursuits),
        *(resource_read(client, url) for url in ('/issues?status=all', '/initiatives?status=all', '/ideas', '/pursuits', '/records')),
        resource_read(client, '/worklogs'),
        resource_read(client, f'/worklogs/{worklog}'),
        resource_read(client, '/queue'),
        resource_read(client, '/initiatives/progress'),
    ]
    resources = list(chain.from_iterable(resources_in(answer) for answer in answers))
    assert {resource['kind'] for resource in resources} == SLATE_KINDS
    reasons: dict[str, set[str]] = {}
    for resource in resources:
        assert not invalid(SHAPE, resource), (resource['name'], invalid(SHAPE, resource))
        metadata = resource['metadata']
        names = [resource['name'], *metadata['owners'], *(relation['name'] for relation in metadata['relations'])]
        for name in [*names, *(resource['status'].get('children') or [])]:
            assert not invalid(COLLECTIONS, name), (resource['name'], name, invalid(COLLECTIONS, name))
        assert not invalid(IDENTIFIERS, metadata['identifiers']), (resource['name'], invalid(IDENTIFIERS, metadata['identifiers']))
        for condition in resource['status']['conditions']:
            assert not invalid(CONDITION_TYPES, condition), (resource['name'], invalid(CONDITION_TYPES, condition))
            reasons.setdefault(condition['type'], set()).add(condition['reason'])
    assert reasons == reasons_slate_kinds_carry()
    worklog_resource = resource_read(client, f'/worklogs/{worklog}')
    assert worklog_resource['status']['children'] == [f'github/example/synthetic/pulls/{records.worklogs[0][0]}']


def reasons_slate_kinds_carry() -> dict[str, set[str]]:
    """Each condition type's reasons that one of slate's kinds carries, as the library's copy lists them.

    A reason names its own `x-kinds` where only some of its type's kinds carry it, as NeedsPerson's
    reasons for the fleet daemon's runs and inbox rows do.
    """
    reasons: dict[str, set[str]] = {}
    for name, definition in CONDITION_TYPES_SCHEMA['$defs'].items():
        for reason in definition['properties']['reason']['oneOf']:
            if SLATE_KINDS & set(reason.get('x-kinds', definition['x-kinds'])):
                reasons.setdefault(name, set()).add(reason['const'])
    return reasons


def path_of(kind: str, key: str, resource: dict[str, Any]) -> str | None:
    """Where the resource carries a key of the record's default answer, or None where it carries it nowhere."""
    if renamed := RENAMED_BY_KIND.get(kind, {}).get(key) or RENAMED.get(key):
        return renamed
    homes = [f'{part}.{key}' for part in ('spec', 'status') if key in resource[part]]
    assert len(homes) <= 1, f'{key} lands at {homes}'
    return homes[0] if homes else None


def at(resource: dict[str, Any], path: str) -> Any:
    value: Any = resource
    for part in path.split('.'):
        value = value[part]
    return value


def carried_as(kind: str, key: str, value: Any) -> Any:
    """The default answer's value as its resource path holds it."""
    match key:
        case 'number' if kind != 'worklog':
            return f'slate/records/{value}'
        case 'name' if kind == 'worklog':
            return f'slate/worklogs/{value}'
        case 'status' if kind == 'idea':
            return 'open' if value is None else value
        case 'issues' | 'initiative_rows' | 'initiatives':
            return [row['number'] for row in value]
    return value


def resource_value(key: str, value: Any) -> Any:
    if key in ('issues', 'initiative_rows', 'initiatives'):
        return [row['number'] if 'number' in row else number_of(row['name']) for row in value]
    return value


def shown(client, number: int, changes: int) -> tuple[str, dict[str, Any]]:
    """The record as its kind's read, with the score, estimate, changes and rows that a show reads beside it."""
    read = ok(client.get(f'/records/{number}'))
    kind, record = read['kind'], read['record'] | {key: read[key] for key in ('score', 'estimate') if key in read}
    if read.get('score') is not None:
        assert {key: read['score'][key] for key in SCORE_CARRIED_FLAT} == {
            key: read['record'][flat] for key, flat in SCORE_CARRIED_FLAT.items()
        }
        record['score'] = {key: value for key, value in read['score'].items() if key not in SCORE_CARRIED_FLAT}
    rows = ok(client.get(f'/records/{number}/changes', params={'limit': changes + 1}))
    record['changes'] = {'rows': rows[:changes], 'older': len(rows) > changes}
    if kind == 'initiative':
        record['issues'] = ok(client.get('/issues', params={'initiative': record['id']}))
    if kind == 'pursuit':
        record['initiative_rows'] = ok(client.get('/initiatives', params={'status': 'all', 'pursuit': number}))
    return kind, record


def unmapped_keys(kind: str, answer: dict[str, Any], resource: dict[str, Any]) -> dict[str, str]:
    """Each key the resource carries nowhere, or carries with another value, and why."""
    problems = {}
    for key, value in answer.items():
        path = path_of(kind, key, resource)
        if path is None:
            problems[key] = 'no path'
        elif resource_value(key, at(resource, path)) != carried_as(kind, key, value):
            problems[key] = f'{path} holds another value'
    return problems


def test_each_key_of_a_shown_record_lands_at_one_resource_path(synthetic):
    client, _, records = synthetic
    for number in (records.waiting_on_person[0], records.initiatives[0], records.ideas[1], records.pursuits[0]):
        kind, record = shown(client, number, changes=3)
        resource = resource_read(client, f'/records/{number}?changes=3')
        assert resource['kind'] == kind
        assert not set(resource['status'].get('score') or {}) & set(SCORE_CARRIED_FLAT)
        assert not unmapped_keys(kind, record, resource), (kind, unmapped_keys(kind, record, resource))


def resource_paths(resource: dict[str, Any]) -> set[str]:
    paths = {'kind', 'name', 'schema_version'}
    for part in ('spec', 'status'):
        paths |= {f'{part}.{key}' for key in resource[part]}
    paths |= {f'metadata.{key}' for key in resource['metadata'] if key != 'identifiers'}
    return paths | {f'metadata.identifiers.{key}' for key in resource['metadata']['identifiers']}


@pytest.mark.parametrize(
    ('url', 'kind'),
    [
        ('/issues?status=all', 'issue'),
        ('/initiatives?status=all', 'initiative'),
        ('/ideas', 'idea'),
        ('/pursuits', 'pursuit'),
        ('/worklogs', 'worklog'),
        ('/records', 'record'),
    ],
)
def test_a_listed_resource_carries_the_default_list_item_s_fields_and_nothing_more(synthetic, url, kind):
    client, _, _ = synthetic
    default = ok(client.get(url))
    items = resource_read(client, url)['items']
    assert [number_of(item['name']) if kind != 'worklog' else item['name'] for item in items] == [
        row['number'] if kind != 'worklog' else f'slate/worklogs/{row["name"]}' for row in default
    ]
    for row, item in zip(default, items, strict=True):
        row_kind = row.get('kind', kind) if kind == 'record' else kind
        assert not unmapped_keys(row_kind, row, item), (item['name'], unmapped_keys(row_kind, row, item))
        carried = {path_of(row_kind, key, item) for key in row}
        assert not resource_paths(item) - carried - DERIVED, (item['name'], resource_paths(item) - carried - DERIVED)


def test_the_ideas_list_keeps_each_ended_idea_beside_the_open_ones_as_resources(synthetic):
    client, _, _ = synthetic
    titles = ('Promote this idea into an issue', 'Fold this idea away', 'Take the folded idea in')
    promoted, folded, into = (
        ok(client.post('/ideas', json={'title': title}), status.HTTP_201_CREATED)['idea']['number'] for title in titles
    )
    ok(client.post(f'/ideas/{promoted}/promote', json={'kind': 'issue', 'autofix': False}))
    ok(client.post(f'/ideas/{folded}/fold', json={'into': into}))
    for state in ('open', 'ended', 'all'):
        default = ok(client.get('/ideas', params={'state': state}))
        answer = resource_read(client, f'/ideas?state={state}')
        assert [number_of(item['name']) for item in answer['items']] == [row['number'] for row in default if row['became'] is None]
        assert answer['ended'] == [row for row in default if row['became'] is not None]
    assert {row['number'] for row in answer['ended']} == {promoted, folded}


def test_each_served_route_lists_both_media_types_under_its_status(api):
    document = api.openapi()
    served = [
        (method, path, content)
        for path, operations in document['paths'].items()
        for method, operation in operations.items()
        for content in (response.get('content', {}) for response in operation['responses'].values())
        if RESOURCE_MEDIA_TYPE in content
    ]
    assert len(served) == len(RESOURCE_ROUTES)
    assert all('application/json' in content for _, _, content in served), [(m, p) for m, p, c in served if 'application/json' not in c]


DATETIME = re.compile(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?')
DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
# A flow id is a trace id: 32 hex digits, drawn at random for each new flow.
FLOW = re.compile(r'\b[0-9a-f]{32}\b')
# A list's feed cursor names transaction ids, which differ on each run.
STEADY_CURSOR = '1.0.0'


def steady(value: Any) -> Any:
    """The answer with each value that changes between runs set to one of its type: a time, a day, an id, a flow, a fraction."""
    match value:
        case dict():
            return {key: STEADY_CURSOR if key == 'feed_cursor' else steady(item) for key, item in value.items()}
        case list():
            return [steady(item) for item in value]
        case bool() | int() | None:
            return value
        case float():
            return 0.5
        case str():
            value = FLOW.sub('0' * 32, UUID.sub('00000000-0000-0000-0000-000000000000', value))
            return DATE.sub('2026-01-01', DATETIME.sub('2026-01-01T00:00:00Z', value))
    raise TypeError(value)


def declared_schema(document: dict[str, Any], method: str, template: str, code: int, media_type: str) -> str:
    """The schema the OpenAPI document names for the route's answer under the media type."""
    schema = document['paths'][f'{API_PREFIX}{template}'][method.lower()]['responses'][str(code)]['content'][media_type]['schema']
    reference = schema.get('$ref') or next(arm['$ref'] for arm in schema['anyOf'] if '$ref' in arm)
    return reference.rsplit('/', 1)[1]


# A number that the synthetic records never reach, which a batch answers as missing.
MISSING_NUMBER = 999999


def test_each_answer_in_the_table_reads_under_the_resource_media_type_and_defaults_stay_json(api, committed_api, monkeypatch):
    client = committed_api.client
    with Session(committed_api.engine) as session:
        records = write_synthetic_records(session, scale=1)
        session.commit()
    issue, initiative, idea, other_idea = records.ready['NothingBlocks'][-1], records.initiatives[0], records.ideas[0], records.ideas[1]
    worklog = '{}.{}'.format(*records.worklogs[0])
    free = records.ready['NothingBlocks'][1]
    document = api.openapi()
    rows: list[dict[str, Any]] = []

    def answer(row: str, method: str, template: str, url: str, code: int = 200, body: Any = None, media_type: str = RESOURCE_MEDIA_TYPE):
        headers = {'Accept': media_type}
        response = client.request(method, url, headers=headers, json=body)
        assert response.status_code == code, show_status_and_response(response)
        assert response.headers['content-type'] == media_type, response.headers['content-type']
        if method == 'GET':
            plain = [client.get(url, headers=accept) for accept in PLAIN_JSON]
            assert {read.headers['content-type'] for read in plain} == {'application/json'}
            assert all(steady(read.json()) == steady(plain[0].json()) for read in plain)
        schema = declared_schema(document, method, template, code, media_type)
        rows.append(
            {'row': row, 'request': f'{method} {template}', 'schema': schema, 'content_type': media_type, 'body': steady(response.json())}
        )
        return response.json()

    answer('one record', 'GET', '/records/{number}', f'/records/{records.waiting_on_person[0]}?changes=2')
    answer('one record', 'GET', '/records/{number}', f'/records/{initiative}?changes=2')
    answer('one record', 'GET', '/records/{number}', f'/records/{idea}')
    answer('one record', 'GET', '/records/{number}', f'/records/{records.pursuits[0]}')
    answer('one record', 'GET', '/issues/{id}', f'/issues/{records.ready["ChildrenOpen"][0]}')
    answer('one record', 'GET', '/worklogs/{name}', f'/worklogs/{worklog}')
    answer('one record', 'GET', '/worklogs/current', '/worklogs/current?session=no-such-session')
    answer('a list', 'GET', '/issues', '/issues?status=all')
    answer('a list', 'GET', '/initiatives', '/initiatives?status=all')
    answer('a list', 'GET', '/ideas', '/ideas')
    answer('a list', 'GET', '/pursuits', '/pursuits')
    answer('a list', 'GET', '/worklogs', '/worklogs')
    answer('a list', 'GET', '/records', '/records')
    answer('a list', 'GET', '/initiatives/progress', '/initiatives/progress')
    answer('an answer embedding whole records', 'GET', '/queue', '/queue')
    answer('a write', 'PATCH', '/issues/{id}', f'/issues/{issue}', body={'title': 'Retitled under the resource media type'})
    answer('a write', 'POST', '/initiatives/{id}/pin', f'/initiatives/{initiative}/pin', body={})
    answer('a write', 'PATCH', '/ideas/{id}', f'/ideas/{idea}', body={'title': 'An idea retitled'})
    answer('a write', 'PATCH', '/pursuits/{ref}', f'/pursuits/{records.pursuits[0]}', body={'summary': 'Gathers it again.'})
    answer('a write', 'POST', '/records/{ref}/dependencies', f'/records/{issue}/dependencies', 201, {'depends_on': free})
    judgment = {'benefit_per_week': 2.0, 'benefit_reason': 'It saves a review a week'}
    answer('a write', 'PUT', '/records/{number}/benefit', f'/records/{issue}/benefit', body=judgment)
    answer('a write', 'POST', '/ideas/{id}/promote', f'/ideas/{other_idea}/promote', body={'kind': 'issue', 'autofix': False})
    answer('a write', 'POST', '/worklogs', '/worklogs', 201, {'record': free, 'opened_by': 'test-person'})
    hold = {'record': initiative, 'holder': 'test-person'}
    ok(client.post('/claims', json=hold))
    held = answer('an answer embedding a record summary', 'POST', '/claims', '/claims', body=hold, media_type='application/json')
    assert held == ok(client.post('/claims', json=hold, headers=RESOURCE))
    assert [effect['code'] for effect in held['warnings']] == ['already_held']
    assert set(held['claim']['record']) == {'number', 'kind', 'title', 'status'}
    # Last, so the fold and the broken composer leave every row above as it was.
    retired = ok(client.post('/ideas', json={'title': 'An idea folded away'}), status.HTTP_201_CREATED)['idea']['number']
    ok(client.post(f'/ideas/{retired}/fold', json={'into': initiative}))
    break_batch_composers_on(monkeypatch, free)
    batch = '&'.join(f'number={number}' for number in (records.waiting_on_person[0], retired, MISSING_NUMBER, free))
    answer('several records', 'GET', '/records/batch', f'/records/batch?{batch}&fields=header')

    document_text = json.dumps(rows, indent=2) + '\n'
    if not ANSWERS_DOCUMENT.exists() or ANSWERS_DOCUMENT.read_text() != document_text:
        ANSWERS_DOCUMENT.write_text(document_text)
        pytest.fail(f'{ANSWERS_DOCUMENT.name} did not hold what the API answers and has been rewritten; commit it')
