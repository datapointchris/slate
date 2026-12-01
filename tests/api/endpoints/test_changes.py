"""The change feed serves each committed trail row once, in commit order, and a restore starts a new epoch."""

from fastapi import status
from sqlalchemy import text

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
