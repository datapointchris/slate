import datetime as dt
import uuid

import pytest
from fastapi import status

from slate import models
from slate.api.callers import FOLLOW_REDIRECTS_HEADER
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.services.record_batches import MOST_NUMBERS
from tests.session_database import insert_test_data_transactional
from tests.util import break_batch_composers_on
from tests.util import place_scores
from tests.util import show_status_and_response

FOLLOW = {FOLLOW_REDIRECTS_HEADER: 'true'}
RESOURCE = {'Accept': RESOURCE_MEDIA_TYPE}


@pytest.fixture
def client(txn_api_logged_in):
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues', 'issue_initiatives')
    return client


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def test_the_record_read_answers_each_kind_with_its_claim_history(client):
    idea = ok(client.post('/ideas', json={'title': 'Run review rounds on a schedule'}), status.HTTP_201_CREATED)['idea']['number']
    initiative = ok(client.get('/initiatives/Ship the issue tracker'))['number']
    issue = next(row['number'] for row in ok(client.get('/issues')) if row['title'] == 'Ready bug with high priority')
    ok(client.post('/claims', json={'record': idea, 'holder': 'agent-a'}))
    ok(client.post(f'/claims/{idea}/release', json={'released_by': 'agent-a'}))

    read = {number: ok(client.get(f'/records/{number}')) for number in (idea, initiative, issue)}
    assert [(answer['kind'], answer['record']['number']) for answer in read.values()] == [
        ('idea', idea),
        ('initiative', initiative),
        ('issue', issue),
    ]
    assert [(claim['holder'], claim['ending']) for claim in read[idea]['record']['claims']] == [('agent-a', 'released')]
    assert read[initiative]['record']['claims'] == []
    assert ok(client.get('/records/999999'), status.HTTP_404_NOT_FOUND)['message'] == 'record 999999 not found'


def test_the_batch_read_answers_several_records_names_a_missing_number_a_retired_number_and_a_failed_item(client, monkeypatch):
    initiative = ok(client.get('/initiatives/Ship the issue tracker'))['number']
    issue = next(row['number'] for row in ok(client.get('/issues')) if row['title'] == 'Ready bug with high priority')
    retired = ok(client.post('/ideas', json={'title': 'Narrate the fleet'}), status.HTTP_201_CREATED)['idea']['number']
    ok(client.post(f'/ideas/{retired}/fold', json={'into': initiative}))
    failing = ok(client.post('/ideas', json={'title': 'Read the fleet each morning'}), status.HTTP_201_CREATED)['idea']['number']

    break_batch_composers_on(monkeypatch, failing)
    # The issue is asked twice and answers once. `#N` names a number as a read of one takes it.
    asked = [('number', ref) for ref in (str(issue), f'#{retired}', '999999', str(failing), str(issue))]
    elsewhere = {'missing': [999999], 'failed': [{'number': failing, 'error': 'Internal server error: RuntimeError'}]}

    batch = ok(client.get('/records/batch', params=asked))
    assert [(item['number'], item['asked_as']) for item in batch['items']] == [(issue, None), (initiative, retired)]
    assert {key: batch[key] for key in elsewhere} == elsewhere
    assert batch['items'] == [ok(client.get(f'/records/{issue}')), ok(client.get(f'/records/{retired}', headers=FOLLOW))]

    resources = ok(client.get('/records/batch', params=asked, headers=RESOURCE))
    assert [item['status']['asked_as'] for item in resources['items']] == [None, retired]
    assert {key: resources[key] for key in elsewhere} == elsewhere
    singles = [client.get(f'/records/{issue}', headers=RESOURCE), client.get(f'/records/{retired}', headers=RESOURCE | FOLLOW)]
    assert resources['items'] == [ok(single) for single in singles]
    # `slate initiatives show <retired> --json` reads the initiative's own route, which names the retired number too.
    assert ok(client.get(f'/initiatives/{retired}', headers=RESOURCE | FOLLOW)) == resources['items'][1]

    header = client.get('/records/batch', params=[*asked, ('fields', 'header')], headers=RESOURCE)
    cut = ok(header)
    assert header.headers['slate-fields'] == 'spec.title,status.state,status.conditions,status.claim,metadata.owners'
    assert [sorted(item['status']) for item in cut['items']] == [
        ['claim', 'conditions', 'state'],
        ['asked_as', 'claim', 'conditions', 'state'],
    ]
    assert cut['items'][0] == ok(client.get(f'/records/{issue}', params={'fields': 'header'}, headers=RESOURCE))
    assert {key: cut[key] for key in elsewhere} == elsewhere

    # Each refusal carries a code, so the CLI tells it from an API that serves no batch read.
    too_many = client.get('/records/batch', params=[('number', str(number)) for number in range(1, MOST_NUMBERS + 2)])
    assert ok(too_many, status.HTTP_422_UNPROCESSABLE_CONTENT)['code'] == 'too_many_records'
    not_a_number = client.get('/records/batch', params={'number': 'batch'})
    assert ok(not_a_number, status.HTTP_422_UNPROCESSABLE_CONTENT)['code'] == 'not_a_record_number'


def test_the_changes_read_every_write_to_an_issue_and_its_rows_with_imported_history_beside(
    client, txn_api_logged_in, app_writes_the_trail
):
    _, session = txn_api_logged_in
    issue = ok(client.post('/issues', json={'autofix': False, 'title': 'Read the changes'}), status.HTTP_201_CREATED)['issue']
    number, issue_id = issue['number'], issue['id']
    ok(client.patch(f'/issues/{number}', json={'title': 'Read every change'}))
    ok(client.post('/comments', json={'record': number, 'body': 'Looks right'}), status.HTTP_201_CREATED)
    ok(client.post('/claims', json={'record': number, 'holder': 'agent-a'}))
    ok(client.post(f'/claims/{number}/wait', json={'holder': 'agent-a', 'waiting_on': 'review'}))
    ok(client.patch(f'/issues/{number}', json={'status': 'completed'}))

    imported = dt.datetime(2026, 10, 20, tzinfo=dt.UTC)
    comment_id, elsewhere = str(uuid.uuid4()), str(uuid.uuid4())
    session.add_all(
        models.RecordChange(changed_ts=imported, actor='person@example.com', table_name=table, record_id=key, operation=op, changes=changes)
        for table, key, op, changes in (
            ('issues', issue_id, 'update', {'claimed_by': {'old': None, 'new': 'person@example.com'}}),
            ('issue_comments', comment_id, 'insert', {'id': {'new': comment_id}, 'issue_id': {'new': issue_id}, 'body': {'new': 'Copied'}}),
            ('issue_comments', comment_id, 'update', {'body': {'old': 'Copied', 'new': 'Copied, edited'}}),
            ('issue_comments', elsewhere, 'insert', {'id': {'new': elsewhere}, 'issue_id': {'new': str(uuid.uuid4())}}),
            ('issue_label_assignments', f'{issue_id},7', 'delete', {'issue_id': {'old': issue_id}, 'label_id': {'old': 7}}),
        )
    )
    session.flush()

    changes = ok(client.get(f'/records/{number}/changes'))
    assert [(row['table_name'], row['operation']) for row in changes] == [
        ('worklogs', 'update'),
        ('claim_waits', 'update'),
        ('issues', 'update'),
        ('claims', 'update'),
        ('claim_waits', 'insert'),
        ('worklogs', 'insert'),
        ('claims', 'insert'),
        ('comments', 'insert'),
        ('issues', 'update'),
        ('issues', 'insert'),
        ('records', 'insert'),
        ('issue_label_assignments', 'delete'),
        ('issue_comments', 'update'),
        ('issue_comments', 'insert'),
        ('issues', 'update'),
    ]
    assert changes[2]['changes']['status'] == {'old': 'open', 'new': 'completed'}
    assert changes[-1]['actor'] == 'person@example.com'
    assert {row['table_name'] for row in changes if row['is_own_row']} == {'issues', 'records'}
    assert ok(client.get(f'/records/{number}/changes', params={'limit': 1})) == changes[:1]


def test_a_promoted_numbers_changes_hold_the_ideas_writes_and_the_initiatives_as_its_own(client):
    number = ok(client.post('/ideas', json={'title': 'Promote me'}), status.HTTP_201_CREATED)['idea']['number']
    ok(client.patch(f'/ideas/{number}', json={'description': 'Its idea write'}))
    ok(client.post(f'/ideas/{number}/promote', json={'summary': 'It is done.'}))
    ok(client.patch(f'/initiatives/{number}', json={'description': 'Its initiative write'}))

    changes = ok(client.get(f'/records/{number}/changes'))
    assert [(row['table_name'], row['operation']) for row in changes if row['is_own_row']] == [
        ('initiatives', 'update'),
        ('initiatives', 'insert'),
        ('records', 'update'),
        ('ideas', 'delete'),
        ('ideas', 'update'),
        ('ideas', 'insert'),
        ('records', 'insert'),
    ]


def test_a_search_reads_every_kind_closed_ones_included_and_unclosed_first(client):
    idea = ok(client.post('/ideas', json={'title': 'Quarry the backlog'}), status.HTTP_201_CREATED)['idea']['number']
    initiative = ok(client.post('/initiatives', json={'summary': 'It is done.', 'name': 'Quarry ideas'}), status.HTTP_201_CREATED)[
        'initiative'
    ]['number']
    closed = ok(client.post('/issues', json={'autofix': False, 'title': 'Old quarry'}), status.HTTP_201_CREATED)['issue']['number']
    ok(client.patch(f'/issues/{closed}', json={'status': 'completed'}))
    urgent = ok(client.post('/issues', json={'autofix': False, 'title': 'A', 'description': 'quarry it'}), status.HTTP_201_CREATED)
    urgent = urgent['issue']['number']

    found = [(row['kind'], row['number']) for row in ok(client.get('/records', params={'search': 'QUARRY'}))]
    assert found == [('issue', urgent), ('initiative', initiative), ('idea', idea), ('issue', closed)]
    assert ok(client.get('/records', params={'search': 'quarry', 'kind': 'idea'}))[0]['number'] == idea


def test_a_quoted_phrase_matches_its_words_side_by_side_in_an_issues_acceptance_too(client):
    def filed(title: str, acceptance: str | None = None) -> int:
        body = {'autofix': False, 'title': title, 'acceptance': acceptance}
        return ok(client.post('/issues', json=body), status.HTTP_201_CREATED)['issue']['number']

    side_by_side = filed('Rename the device login')
    in_acceptance = filed('Rename a command', acceptance='No doc names device login.')
    apart = filed('Login on a device')

    found = {row['number'] for row in ok(client.get('/records', params={'search': '"device login"'}))}
    assert {side_by_side, in_acceptance} <= found and apart not in found
    assert apart in {row['number'] for row in ok(client.get('/records', params={'search': 'device login'}))}
    ok(client.get('/records', params={'search': '"device login'}), status.HTTP_422_UNPROCESSABLE_CONTENT)


def test_a_number_finds_its_own_record_first_closed_or_not_then_the_records_citing_it(client):
    named = ok(client.post('/issues', json={'autofix': False, 'title': 'The six audits start'}), status.HTTP_201_CREATED)['issue']['number']
    ok(client.patch(f'/issues/{named}', json={'status': 'completed'}))
    citing = ok(client.post('/initiatives', json={'summary': f'Nothing runs before {named}.', 'name': 'Audits'}), status.HTTP_201_CREATED)
    citing = citing['initiative']['number']
    for typed in (str(named), f'#{named}'):
        found = [row['number'] for row in ok(client.get('/records', params={'search': typed}))]
        assert found[0] == named and citing in found, typed


def test_a_number_read_as_the_wrong_kind_names_the_kind_that_holds_it(client):
    initiative = ok(client.get('/initiatives/Ship the issue tracker'))['number']
    refused = ok(client.get(f'/issues/{initiative}'), status.HTTP_404_NOT_FOUND)
    assert refused['message'] == f'issue {initiative} not found: #{initiative} is an initiative'


def test_placed_scores_replay_each_days_last_write_from_the_trail(client, txn_api_logged_in, app_writes_the_trail):
    _, session = txn_api_logged_in

    def filed(title: str) -> int:
        return ok(client.post('/issues', json={'autofix': False, 'title': title}), status.HTTP_201_CREATED)['issue']['number']

    moved, closed = filed('Moved by three passes'), filed('Closed since')
    place_scores(session, {moved: 0.9, closed: 0.4})
    ok(client.patch(f'/issues/{closed}', json={'status': 'completed'}))
    today = dt.datetime.now(dt.UTC).date()

    def noon(days_ago: int) -> dt.datetime:
        return dt.datetime.combine(today - dt.timedelta(days=days_ago), dt.time(12), dt.UTC)

    session.add_all(
        models.RecordChange(
            changed_ts=noon(days_ago),
            table_name='records',
            record_id=str(moved),
            operation='update',
            changes={'placed_score': {'old': old, 'new': new}},
        )
        for days_ago, old, new in ((3, None, 0.2), (1, 0.2, 0.5))
    )
    session.flush()

    since = dt.datetime.combine(today - dt.timedelta(days=4), dt.time.min, dt.UTC)
    read = ok(client.get('/records/placed-scores', params={'since': since.isoformat(), 'timezone': 'UTC'}))
    assert read['days'] == [str(today - dt.timedelta(days=days_ago)) for days_ago in (4, 3, 2, 1, 0)]
    assert [row for row in read['records'] if row['number'] in (moved, closed)] == [{'number': moved, 'scores': [None, 0.2, 0.2, 0.5, 0.9]}]
