"""`fields` cuts a read to the paths it names, keeps every key the resource shape requires, and composes only what those paths read."""

import datetime as dt
from contextlib import contextmanager
from typing import Any

import pytest
import time_machine
from fastapi import status
from sqlalchemy import event
from sqlalchemy.orm import Session

from slate.api.field_selection import KINDS
from slate.api.field_selection import PATHS
from slate.api.field_selection import SELECTED_FIELDS_MEDIA_TYPE
from slate.api.field_selection import SETS
from slate.api.resource_answers import FIELDS_HEADER
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.services.record_scores import SCORES
from tests.api.get_route_reads import AGENT_SESSION
from tests.api.get_route_reads import seed
from tests.api.test_resource_answers import SHAPE
from tests.api.test_resource_answers import invalid
from tests.api.test_resource_answers import number_of
from tests.test_data.synthetic_records import SyntheticRecords
from tests.test_data.synthetic_records import write_synthetic_records
from tests.util import show_status_and_response

RESOURCE = {'Accept': RESOURCE_MEDIA_TYPE}
SELECTED = {'Accept': SELECTED_FIELDS_MEDIA_TYPE}


def ok(response, code=status.HTTP_200_OK) -> Any:
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


@pytest.fixture
def synthetic(txn_api_logged_in) -> tuple[Any, Session, SyntheticRecords]:
    client, session = txn_api_logged_in
    return client, session, write_synthetic_records(session, scale=1)


@contextmanager
def counted(session: Session):
    """How many statements the block sends, and whether it derived every score."""
    sent = {'statements': 0, 'scores': 0}
    scores = SCORES.scores

    def counting(*_args, **_kwargs) -> None:
        sent['statements'] += 1

    def taking(*args, **kwargs):
        sent['scores'] += 1
        return scores(*args, **kwargs)

    engine = session.get_bind().engine
    event.listen(engine, 'before_cursor_execute', counting)
    SCORES.scores = taking  # type: ignore[method-assign]
    try:
        yield sent
    finally:
        SCORES.scores = scores  # type: ignore[method-assign]
        event.remove(engine, 'before_cursor_execute', counting)


ABSENT = object()


def at(resource: dict[str, Any], path: str) -> Any:
    """The value at `path`, or `ABSENT` where a key the shape leaves out while it holds nothing is left out."""
    value: Any = resource
    for segment in path.split('.'):
        if segment not in value:
            return ABSENT
        value = value[segment]
    return value


def test_fields_keeps_the_required_keys_answers_only_the_selected_runs_no_score_derivation_unselected_and_refuses_an_unknown_path(
    synthetic,
):
    client, session, written = synthetic
    initiative = written.initiatives[0]
    whole = ok(client.get(f'/records/{initiative}', headers=RESOURCE))
    with counted(session) as cut_read:
        cut = ok(client.get(f'/records/{initiative}?fields=header', headers=RESOURCE))
    with counted(session) as whole_read:
        ok(client.get(f'/records/{initiative}', headers=RESOURCE))

    assert invalid(SHAPE, cut) == []
    assert {key: cut[key] for key in ('schema_version', 'kind', 'name')} == {key: whole[key] for key in ('schema_version', 'kind', 'name')}
    assert cut['metadata'] == {'identifiers': whole['metadata']['identifiers'], 'owners': whole['metadata']['owners']}
    assert cut['spec'] == {'title': whole['spec']['title']}
    assert cut['status'] == {key: whole['status'][key] for key in ('state', 'conditions', 'claim')}
    assert (cut_read['scores'], whole_read['scores']) == (0, 1)
    assert cut_read['statements'] < whole_read['statements']

    refused = client.get(f'/records/{initiative}?fields=spec.nonesuch', headers=RESOURCE)
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(refused)
    assert (refused.json()['code'], refused.json()['field']) == ('unknown_field', 'spec.nonesuch')
    assert 'spec.title' in refused.json()['message']
    assert 'header' in refused.json()['message']


def test_an_edit_naming_fields_answers_them_and_derives_no_score_where_one_naming_none_composes_whole(synthetic):
    """slate's CLI edits name what they print, so a title edit derives no score. A PATCH naming no fields composes as before."""
    client, session, written = synthetic
    edits = {
        f'/issues/{written.ready["NothingBlocks"][0]}': {'title': 'Renamed'},
        f'/initiatives/{written.initiatives[0]}': {'summary': 'Holds the renamed unit.'},
        f'/ideas/{written.ideas[0]}': {'title': 'Renamed'},
    }
    for path, body in edits.items():
        with counted(session) as cut_write:
            cut = ok(client.patch(f'{path}?fields=spec.title,status.state', json=body, headers=RESOURCE))
        with counted(session) as whole_write:
            whole = ok(client.patch(path, json=body, headers=RESOURCE))
        assert cut['resource']['spec'] == {'title': whole['resource']['spec']['title']}, path
        assert cut['resource']['status'] == {'state': whole['resource']['status']['state']}, path
        assert (cut_write['scores'], whole_write['scores']) == (0, 1), path


def test_each_path_composed_alone_reads_as_the_whole_answer_does(synthetic):
    """Each path's declared derivations are enough: its value matches the whole read's, so no skipped derivation reaches it."""
    client, _, written = synthetic
    numbers = {
        'issue': [written.ready['DependencyOpen'][0], written.merge_held[0], written.ready['ChildrenOpen'][0], written.ready['Claimed'][0]],
        'initiative': written.initiatives[:1],
        'idea': written.ideas,
        'pursuit': written.pursuits,
    }
    # A judged benefit gives each a score, which the stand-in for a skipped score never holds.
    for number in (*numbers['issue'], *numbers['initiative'], *numbers['idea']):
        ok(client.put(f'/records/{number}/benefit', json={'benefit_per_week': 5.0, 'benefit_reason': 'Saves a read a day'}))
    # A score's age factor moves with the clock, so every read is taken at one instant.
    with time_machine.travel(dt.datetime.now(dt.UTC), tick=False):
        for kind, chosen in numbers.items():
            for number in chosen:
                whole = ok(client.get(f'/records/{number}?changes=3', headers=RESOURCE))
                for path in PATHS[kind]:
                    if path == 'status.changes':
                        continue
                    cut = ok(client.get(f'/records/{number}?fields={path}', headers=RESOURCE))
                    assert at(cut, path) == at(whole, path), f'{kind} {number} {path}'
                cut = ok(client.get(f'/records/{number}?fields=status.changes&changes=3', headers=RESOURCE))
                assert cut['status'] == {'changes': whole['status']['changes']}


def test_a_set_and_a_group_spell_out_their_paths_and_a_list_cuts_each_resource(synthetic):
    client, _, written = synthetic
    issue = written.ready['NothingBlocks'][0]
    described = ok(client.get(f'/issues/{issue}?fields=header-and-description,RecordParts', headers=RESOURCE))
    assert set(described['spec']) == {'title', 'description', 'acceptance', 'footprint'}
    assert set(described['status']) == {'state', 'conditions', 'claim', 'claims', 'comments', 'documents', 'artifacts', 'redirected_from'}
    listed = ok(client.get('/issues?fields=spec.title', headers=RESOURCE))
    assert listed['items'] and all(item['spec'].keys() == {'title'} and item['status'] == {} for item in listed['items'])
    queue = ok(client.get('/queue?fields=spec.title', headers=RESOURCE))
    assert all(row['resource']['spec'].keys() == {'title'} for row in queue['queue'])


def test_an_issue_list_cut_to_status_estimate_carries_each_issue_s_estimates_as_its_read_does(synthetic):
    """A row of an issue with no estimate leaves the key out, where a read of the issue answers null."""
    client, _, _ = synthetic
    listed = ok(client.get('/issues?fields=status.estimate', headers=RESOURCE))['items']
    assert any(item['status'] for item in listed)
    for item in listed:
        read = ok(client.get(f'/records/{number_of(item["name"])}?fields=status.estimate', headers=RESOURCE))
        assert item['status'].get('estimate') == read['status']['estimate'], item['name']


def test_a_count_of_changes_selects_them_and_status_changes_alone_is_refused(synthetic):
    client, _, written = synthetic
    issue = written.issues[0]
    read = ok(client.get(f'/records/{issue}?fields=spec.title&changes=2', headers=RESOURCE))
    assert set(read['status']) == {'changes'}
    refused = client.get(f'/records/{issue}?fields=status.changes', headers=RESOURCE)
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(refused)
    assert (refused.json()['code'], refused.json()['field']) == ('changes_count_required', 'status.changes')


def test_plain_json_answers_whole_and_each_cut_answer_names_its_media_type_and_its_paths(synthetic):
    """A generated client sending `fields` as plain JSON gets its declared schema, and a CLI tells a cut answer by its header."""
    client, _, written = synthetic
    issue = written.issues[0]
    plain = client.get(f'/issues/{issue}?fields=header')
    assert ok(plain) == ok(client.get(f'/issues/{issue}')) and FIELDS_HEADER not in plain.headers
    cut_issue = client.get(f'/issues/{issue}?fields=spec.title', headers=RESOURCE)
    assert ok(cut_issue)['spec'] == {'title': ok(plain)['title']} and cut_issue.headers[FIELDS_HEADER] == 'spec.title'
    assert ok(client.get('/claims?fields=record_number,holder')) == ok(client.get('/claims'))
    claims = client.get('/claims?fields=record_number,holder', headers=SELECTED)
    assert ok(claims) and all(claim.keys() == {'record_number', 'holder'} for claim in claims.json())
    assert (claims.headers['content-type'], claims.headers[FIELDS_HEADER]) == (SELECTED_FIELDS_MEDIA_TYPE, 'record_number,holder')
    for accept in ({}, SELECTED):
        refused = client.get('/claims?fields=header', headers=accept)
        assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(refused)


def test_slate_show_of_an_initiative_cut_to_its_issues_titles_says_which_issue_holds_each_title(synthetic):
    client, _, written = synthetic
    initiative = written.initiatives[0]
    whole = ok(client.get(f'/records/{initiative}', headers=RESOURCE))
    cut = ok(client.get(f'/records/{initiative}?fields=status.issues.spec.title', headers=RESOURCE))
    issues = cut['status']['issues']
    assert issues and [issue['name'] for issue in issues] == [issue['name'] for issue in whole['status']['issues']]
    assert all(invalid(SHAPE, issue) == [] and issue['spec'].keys() == {'title'} and issue['metadata']['identifiers'] for issue in issues)


def test_the_vocabulary_serves_each_kind_s_paths_the_groups_the_sets_and_the_routes(synthetic):
    client, _, _ = synthetic
    served = ok(client.get('/vocabulary?fields=fields'))['fields']
    kinds = {kind['kind']: kind for kind in served['kinds']}
    assert set(KINDS) <= set(kinds)
    assert {'path': 'status.score', 'needs': ['score']} in kinds['issue']['paths']
    assert {group['name'] for group in served['groups']} >= {'RecordParts', 'ScoreStanding'}
    assert {fieldset['name']: fieldset['members'] for fieldset in served['sets']} == SETS
    routes = {route['route']: route for route in served['routes']}
    assert routes['/records/{number}']['cuts'] == 'resource'
    assert routes['/records/{number}']['media_type'] == RESOURCE_MEDIA_TYPE
    assert routes['/totals'] == {'route': '/totals', 'cuts': 'answer', 'media_type': SELECTED_FIELDS_MEDIA_TYPE, 'kinds': ['WorkTotals']}


def report_amounts(client, at: dt.datetime) -> None:
    moment = {'key': f'fields-{at.timestamp()}', 'spent_ts': (at - dt.timedelta(minutes=1)).isoformat(), 'amounts': {'output': 7.0}}
    with time_machine.travel(at, tick=False):
        ok(client.put(f'/sessions/{AGENT_SESSION}/amounts', json={'moments': [{**moment, 'model': 'claude-opus-5-5'}]}))


def test_totals_with_no_spend_selected_answers_304_after_spend_alone_moves(committed_api):
    client = committed_api.client
    seed(client, committed_api.engine, dt.datetime.now(dt.UTC))
    counts = client.get('/totals?fields=worklog_count,link_counts', headers=SELECTED)
    spend = client.get('/totals?fields=amounts', headers=SELECTED)
    report_amounts(client, dt.datetime.now(dt.UTC) + dt.timedelta(seconds=1))
    again = client.get('/totals?fields=worklog_count,link_counts', headers={**SELECTED, 'If-None-Match': counts.headers['etag']})
    spent = client.get('/totals?fields=amounts', headers={**SELECTED, 'If-None-Match': spend.headers['etag']})
    assert again.status_code == status.HTTP_304_NOT_MODIFIED, show_status_and_response(again)
    assert spent.status_code == status.HTTP_200_OK, show_status_and_response(spent)
    assert spent.json()['amounts'] != spend.json()['amounts']
