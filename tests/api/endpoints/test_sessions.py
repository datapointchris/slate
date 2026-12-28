import datetime as dt

import pytest
from fastapi import status
from sqlalchemy import text

from tests.session_database import insert_test_data_transactional
from tests.util import show_status_and_response

TOKEN_WEIGHTS = """
cost:
  unit: input-token-equivalents
  basis: a test
  kinds: {uncached_input: 1.0, cache_write: 1.25, cache_read: 0.1, output: 5.0}
"""


@pytest.fixture
def client(txn_api_logged_in):
    """A client under weights declaring the four token kinds, as a deployment reporting Claude Code's tokens applies."""
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues')
    ok(client.put('/weights', json={'file': TOKEN_WEIGHTS}))
    return client


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def number(client, title: str) -> int:
    return next(row['number'] for row in ok(client.get('/issues', params={'status': 'all'})) if row['title'] == title)


def moment(key: str, spent: dt.datetime, uncached_input: int, cache_write: int, cache_read: int, output: int) -> dict:
    amounts = {'uncached_input': uncached_input, 'cache_write': cache_write, 'cache_read': cache_read, 'output': output}
    return {'key': key, 'spent_ts': spent.isoformat(), 'model': 'claude-opus-5-5', 'amounts': amounts}


def warned(answer: dict) -> list[str]:
    return [warning['code'] for warning in answer['warnings']]


def test_a_session_in_two_worklogs_reports_once_each_worklog_sums_its_span_and_reporting_again_changes_nothing(client):
    """A moment goes to the span holding it, a moment outside every span to the session alone."""
    bug = number(client, 'Ready bug with high priority')
    chore = number(client, 'Ready chore with low priority')
    start = {'opened_by': 'claude-code/s1', 'session': 's1'}
    first = ok(client.post('/worklogs', json={'record': bug, **start}), status.HTTP_201_CREATED)['worklog']
    second = ok(client.post('/worklogs', json={'record': chore, **start}), status.HTTP_201_CREATED)['worklog']
    entered_first = dt.datetime.fromisoformat(first['spans'][0]['started_ts'])
    entered_second = dt.datetime.fromisoformat(second['spans'][0]['started_ts'])

    report = {
        'host': 'desk',
        'moments': [
            moment('msg_before', entered_first - dt.timedelta(minutes=5), 3, 30_000, 0, 120),
            moment('msg_first', entered_first, 2, 400, 31_000, 90),
            moment('msg_second', entered_second + dt.timedelta(minutes=1), 1, 600, 32_000, 75),
            {**moment('msg_subagent', entered_second + dt.timedelta(minutes=2), 4, 9_000, 1_000, 300), 'subagent': 'a1'},
        ],
    }
    reported = ok(client.put('/sessions/s1/amounts', json=report))
    assert reported['warnings'] == []

    spent = {name: ok(client.get(f'/worklogs/{name}'))['amounts'] for name in (f'{bug}.1', f'{chore}.1')}
    assert spent == {
        f'{bug}.1': {'uncached_input': 2, 'cache_write': 400, 'cache_read': 31_000, 'output': 90},
        f'{chore}.1': {'uncached_input': 5, 'cache_write': 9_600, 'cache_read': 33_000, 'output': 375},
    }
    held = reported['session']
    assert held['message_count'] == 4
    assert held['amounts_outside_worklogs'] == {'uncached_input': 3, 'cache_write': 30_000, 'cache_read': 0, 'output': 120}
    assert held['amounts'] == {'cache_read': 64_000, 'cache_write': 40_000, 'output': 585, 'uncached_input': 10}

    again = ok(client.put('/sessions/s1/amounts', json=report))
    assert warned(again) == ['usage_unchanged']
    assert again['session'] == held


HOURLY_SUMS = text('SELECT span_id, spent_hour, kind, amount, amount_rows FROM span_hour_amounts')
RAW_SUMS = text("""
SELECT moment.span_id, date_trunc('hour', moment.spent_ts, 'UTC'), amount.kind, sum(amount.amount), count(*)
FROM cost_amounts AS amount JOIN cost_moments AS moment ON moment.key = amount.key
GROUP BY 1, 2, 3
""")


def test_the_hourly_sums_equal_the_moments_after_every_kind_of_write(txn_api_logged_in):
    """Every read over all spans sums span_hour_amounts, so its triggers have to follow each write a report or a span's delete makes."""
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues')
    start = {'opened_by': 'claude-code/s1', 'session': 's1'}
    first = ok(client.post('/worklogs', json={'record': number(client, 'Ready bug with high priority'), **start}), status.HTTP_201_CREATED)
    second = ok(
        client.post('/worklogs', json={'record': number(client, 'Ready chore with low priority'), **start}), status.HTTP_201_CREATED
    )
    entered_first = dt.datetime.fromisoformat(first['worklog']['spans'][0]['started_ts'])
    entered_second = dt.datetime.fromisoformat(second['worklog']['spans'][0]['started_ts'])

    def matches() -> bool:
        return set(map(tuple, session.execute(HOURLY_SUMS))) == set(map(tuple, session.execute(RAW_SUMS)))

    earlier = moment('msg_earlier', entered_first - dt.timedelta(hours=2), 3, 30_000, 0, 120)
    inside = moment('msg_first', entered_first, 2, 400, 31_000, 90)
    moving = moment('msg_moving', entered_second + dt.timedelta(minutes=1), 1, 600, 32_000, 75)
    ok(client.put('/sessions/s1/amounts', json={'moments': [earlier, inside, moving]}))
    assert matches()

    grown = {**inside, 'amounts': {**inside['amounts'], 'output': 500}}
    dropped_kind = {**moving, 'spent_ts': entered_first.isoformat(), 'amounts': {'output': 75}}
    latest = moment('msg_latest', entered_second + dt.timedelta(minutes=2), 1, 1, 1, 1)
    ok(client.put('/sessions/s1/amounts', json={'moments': [grown, dropped_kind, latest]}))
    assert matches()

    session.execute(text("DELETE FROM worklog_spans WHERE id = (SELECT span_id FROM cost_moments WHERE key = 'msg_latest')"))
    assert matches()
    assert session.scalar(text('SELECT count(*) FROM span_hour_amounts WHERE amount_rows = 0')) == 0


def test_a_session_report_keeps_the_first_holder_and_never_shrinks(client):
    """Claude Code continues a session under a new id, its transcript repeating the parent's moments and their keys.

    A hook that read a transcript cut short sends fewer moments, or a moment caught mid-write with less output.
    """
    now = dt.datetime.now(dt.UTC)
    parent = [moment('msg_a', now - dt.timedelta(minutes=9), 1, 10, 100, 5), moment('msg_b', now - dt.timedelta(minutes=8), 1, 20, 200, 6)]
    ok(client.put('/sessions/parent/amounts', json={'moments': parent}))
    own = moment('msg_c', now - dt.timedelta(minutes=1), 2, 30, 300, 7)
    subagent = {**moment('msg_d', now - dt.timedelta(seconds=30), 1, 30, 300, 9), 'subagent': 'a1'}
    child = ok(client.put('/sessions/child/amounts', json={'moments': [*parent, own, subagent]}))
    assert warned(child) == ['moments_held_by_another_session']
    assert (child['session']['message_count'], child['session']['amounts']) == (
        2,
        {'uncached_input': 3, 'cache_write': 60, 'cache_read': 600, 'output': 16},
    )
    assert ok(client.get('/sessions/parent'))['message_count'] == 2
    held = ok(client.get('/sessions/child'))

    mid_write = {**own, 'amounts': {**own['amounts'], 'output': 3}}
    shrunk = ok(client.put('/sessions/child/amounts', json={'moments': [mid_write, subagent]}))
    assert (warned(shrunk), shrunk['session']) == (['usage_unchanged'], held)
    for short in ([], [own]):
        answer = ok(client.put('/sessions/child/amounts', json={'moments': short}))
        assert (warned(answer), answer['session']) == (['usage_stale'], held)


def test_a_report_through_the_newest_real_moment_replaces_a_moved_request_and_a_synthetic_notice(client):
    """A warehouse report names a subagent's request on the session's own thread until its transcript line merges.

    A transcript reader also reported Claude Code's `<synthetic>` lines, which the warehouse drops.
    """
    now = dt.datetime.now(dt.UTC)
    turn = moment('msg_turn', now - dt.timedelta(minutes=2), 1, 10, 100, 5)
    unmerged = moment('req_subagent', now - dt.timedelta(minutes=1), 1, 20, 200, 6)
    notice = {**moment('msg_notice', now, 0, 0, 0, 0), 'model': '<synthetic>'}
    ok(client.put('/sessions/s1/amounts', json={'moments': [turn, unmerged, notice]}))
    merged = {**unmerged, 'key': 'msg_subagent', 'subagent': 'a1'}
    answer = ok(client.put('/sessions/s1/amounts', json={'moments': [turn, merged]}))
    assert (warned(answer), answer['session']['message_count']) == ([], 2)


def test_a_kind_no_weights_declare_is_kept_at_weight_0_and_weights_show_lists_it(client):
    hours = {'key': 'shift_1', 'spent_ts': dt.datetime.now(dt.UTC).isoformat(), 'amounts': {'hours': 1.5}}
    answer = ok(client.put('/sessions/pairing/amounts', json={'moments': [hours]}))
    assert (warned(answer), answer['session']['amounts']) == (['kinds_undeclared'], {'hours': 1.5})
    assert ok(client.get('/weights'))['undeclared_kinds'] == [{'kind': 'hours', 'amount': 1.5}]
    applied = ok(client.put('/weights', json={'file': TOKEN_WEIGHTS + '# the same kinds again\n'}))
    assert (warned(applied), applied['weights']['undeclared_kinds']) == (['kinds_undeclared'], [{'kind': 'hours', 'amount': 1.5}])
