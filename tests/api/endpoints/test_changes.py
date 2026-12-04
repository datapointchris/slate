"""The change feed serves each committed trail row once, in commit order, and a restore starts a new epoch."""

from fastapi import status
from sqlalchemy import text

from slate.services.change_feed import Cursor
from tests.util import show_status_and_response

LABEL = 'INSERT INTO issue_labels (slug, description) VALUES (:slug, :slug)'


def ok(response) -> dict:
    assert response.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED), show_status_and_response(response)
    return response.json()


def served_labels(changes: list[dict]) -> list[str]:
    return [change['changes']['slug']['new'] for change in changes if change['table_name'] == 'issue_labels']


def test_the_change_feed_serves_a_late_commit_after_a_later_id(committed_api):
    client = committed_api.client
    start = ok(client.get('/changes'))['next']
    with committed_api.engine.connect() as late, committed_api.engine.connect() as early:
        late.begin()
        late.execute(text(LABEL), {'slug': 'committed-late'})
        with early.begin():
            early.execute(text(LABEL), {'slug': 'committed-first'})
        held_back = ok(client.get('/changes', params={'after': start}))
        assert held_back['changes'] == []
        assert held_back['next'] == start
        late.commit()

    served = ok(client.get('/changes', params={'after': start}))
    assert served_labels(served['changes']) == ['committed-late', 'committed-first']
    late_id, first_id = (change['id'] for change in served['changes'])
    assert late_id < first_id


def test_a_cursor_from_before_a_restore_answers_feed_restored(committed_api):
    client = committed_api.client
    ok(client.post('/labels', json={'slug': 'before-the-restore', 'description': 'written on the old server'}))
    before = ok(client.get('/changes'))
    assert served_labels(before['changes']) == ['before-the-restore']
    with committed_api.superuser.begin() as connection:
        connection.execute(
            text('UPDATE audit_trail SET xact_id = (pg_snapshot_xmax(pg_current_snapshot())::text::bigint + 1000000)::text::xid8')
        )

    gone = client.get('/changes', params={'after': before['next']})
    assert gone.status_code == status.HTTP_410_GONE, show_status_and_response(gone)
    restored = gone.json()
    assert restored['code'] == 'feed_restored'
    assert restored['epoch'] == before['epoch'] + 1
    ok(client.post('/labels', json={'slug': 'after-the-restore', 'description': 'written on the new server'}))
    after = ok(client.get('/changes', params={'after': restored['start']}))
    assert served_labels(after['changes']) == ['after-the-restore']


CLOUDEVENTS = {'Accept': 'application/cloudevents-batch+json'}
RESOURCE = {'Accept': 'application/vnd.fleet.resource+json'}


def events_after(client, cursor: str) -> tuple[list[dict], str]:
    """The CloudEvents after `cursor`, and the cursor the answer's header moved to."""
    response = client.get('/changes', params={'after': cursor}, headers=CLOUDEVENTS)
    assert response.status_code == status.HTTP_200_OK, show_status_and_response(response)
    assert response.headers['content-type'] == 'application/cloudevents-batch+json'
    return response.json(), response.headers['slate-feed-cursor']


def test_the_feed_answers_cloudevents_only_when_asked_and_names_each_record_written(committed_api):
    client = committed_api.client
    start = ok(client.get('/changes'))['next']
    number = ok(client.post('/issues', json={'title': 'Stream each write'}))['issue']['number']
    ok(client.post('/labels', json={'slug': 'no-record-holds-it', 'description': 'a write to no resource'}))

    plain = client.get('/changes', params={'after': start})
    assert plain.headers['content-type'] == 'application/json'
    assert plain.headers['slate-feed-cursor'] == ok(plain)['next']
    events, moved_to = events_after(client, start)
    assert moved_to == ok(plain)['next']
    assert {event['subject'] for event in events} == {f'slate/records/{number}'}
    own = next(event for event in events if event['data']['table_name'] == 'issues')
    assert own['type'] == 'slate.resource_changed' and own['source'] == 'slate' and own['specversion'] == '1.0'
    assert own['id'] == f'{own["data"]["id"]}/slate/records/{number}'
    assert own['data']['is_own_row'] is True
    assert events_after(client, own['feedcursor'])[0] == events[events.index(own) + 1 :]


def test_a_write_between_a_list_and_its_first_follow_reaches_the_follow(committed_api):
    client = committed_api.client
    number = ok(client.post('/issues', json={'title': 'Listed, then edited'}))['issue']['number']
    listed = client.get('/records', headers=RESOURCE)
    cursor = listed.json()['feed_cursor']
    assert listed.headers['slate-feed-cursor'] == cursor
    shown = client.get(f'/records/{number}')
    assert Cursor.parse(shown.headers['slate-feed-cursor']) >= Cursor.parse(cursor)
    ok(client.patch(f'/issues/{number}', json={'title': 'Edited after the list'}))

    events, _ = events_after(client, cursor)
    edits = [event for event in events if event['data']['operation'] == 'update' and 'title' in event['data']['changes']]
    assert [event['subject'] for event in edits] == [f'slate/records/{number}']


def test_a_worklog_and_each_span_in_it_are_events_on_the_worklog(committed_api):
    client = committed_api.client
    number = ok(client.post('/issues', json={'title': 'Work it'}))['issue']['number']
    cursor = ok(client.get('/worklogs', headers=RESOURCE))['feed_cursor']
    start = {'record': number, 'opened_by': 'claude-code/one', 'session': 'one', 'step': 'build'}
    worklog = ok(client.post('/worklogs', json=start))['worklog']['name']

    events, _ = events_after(client, cursor)
    by_subject = {(event['subject'], event['data']['table_name']) for event in events}
    assert (f'slate/worklogs/{worklog}', 'worklogs') in by_subject
    assert (f'slate/worklogs/{worklog}', 'worklog_spans') in by_subject
    assert (f'slate/records/{number}', 'worklogs') in by_subject
