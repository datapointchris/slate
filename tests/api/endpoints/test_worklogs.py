import datetime as dt
import re

import pytest
from fastapi import status
from sqlalchemy import event
from sqlalchemy import select
from sqlalchemy import update

from slate import models
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.services.changed_since import MOVED_WITH
from slate.services.changed_since import claim_parts
from slate.services.changed_since import worklog_parts
from slate.services.claim_views import claims_on_records
from slate.services.worklog_views import WORKLOG_LOAD_OPTIONS
from slate.services.worklog_views import worklog_views
from tests.session_database import insert_test_data_transactional
from tests.util import show_status_and_response

WORKLOGS = '/worklogs'


@pytest.fixture
def client(txn_api_logged_in):
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues', 'issue_labels', 'issue_initiatives')
    return client


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def number(client, title: str) -> int:
    return next(row['number'] for row in ok(client.get('/issues', params={'status': 'all'})) if row['title'] == title)


def codes(effects: list[dict]) -> list[tuple[str, int | None]]:
    return [(effect['code'], effect['record']) for effect in effects]


def current(client, session: str) -> str | None:
    worklog = ok(client.get(f'{WORKLOGS}/current', params={'session': session}))
    return worklog and worklog['name']


def test_a_session_holding_one_issue_then_another_leaves_two_worklogs_and_resuming_the_first_takes_it_back(client):
    """Each worklog lists the session with its span, and the first its commit. Resuming the parked first returns the session to it."""
    bug = number(client, 'Ready bug with high priority')
    chore = number(client, 'Ready chore with low priority')
    where = {'holder': 'claude-code/s1', 'session': 's1', 'host': 'desk'}

    first = ok(client.post('/claims', json={'record': bug, 'directory': '/work/bug', **where}))
    assert (codes(first['side_effects']), first['claim']['worklog']) == ([('worklog_opened', bug)], f'{bug}.1')
    assert current(client, 's1') == f'{bug}.1'
    commit = {'kind': 'commit', 'ref': '4fca8f1', 'repo': 'slate', 'session': 's1', 'linked_by': 'claude-code/s1'}
    ok(client.post(f'{WORKLOGS}/{bug}.1/links', json=commit))

    second = ok(client.post('/claims', json={'record': chore, 'directory': '/work/chore', **where}))
    assert codes(second['side_effects']) == [('worklog_opened', chore), ('session_left_worklog', bug)]
    assert current(client, 's1') == f'{chore}.1'

    on_bug = ok(client.get(f'{WORKLOGS}/{bug}.1'))
    on_chore = ok(client.get(f'{WORKLOGS}/{chore}.1'))
    (left,) = on_bug['spans']
    (joined,) = on_chore['spans']
    assert (left['session'], left['directory'], joined['session'], joined['directory']) == ('s1', '/work/bug', 's1', '/work/chore')
    assert joined['ended_ts'] is None
    assert dt.datetime.fromisoformat(left['ended_ts']) == dt.datetime.fromisoformat(joined['started_ts'])
    assert [(link['kind'], link['ref'], link['session']) for link in on_bug['links']] == [('commit', '4fca8f1', 's1')]
    assert (on_bug['state'], on_bug['stage'], on_chore['stage']) == ('live', 'committed', 'started')

    ok(client.post(f'/claims/{bug}/wait', json={'holder': 'claude-code/s1', 'waiting_on': 'slate#3 to merge'}))
    resumed = ok(client.post(f'/claims/{bug}/resume', json={'holder': 'claude-code/s1', 'session': 's1'}))
    assert codes(resumed['side_effects']) == [('session_left_worklog', chore), ('session_rejoined_worklog', bug)]
    assert current(client, 's1') == f'{bug}.1'


def test_a_worklog_started_with_no_claim_warns_of_another_open_one_and_ends_by_hand_or_with_its_record(client):
    idea = ok(client.post('/ideas', json={'title': 'Review rounds on a schedule'}), status.HTTP_201_CREATED)['idea']['number']

    started = ok(client.post(WORKLOGS, json={'record': idea, 'opened_by': 'claude-code/s2', 'session': 's2'}), status.HTTP_201_CREATED)
    discussion = started['worklog']
    assert (discussion['name'], discussion['claim'], discussion['state']) == (f'{idea}.1', None, 'live')
    second = ok(client.post(WORKLOGS, json={'record': idea, 'opened_by': 'chris@desk'}), status.HTTP_201_CREATED)
    assert codes(second['warnings']) == [('open_worklog', idea)]

    finished = ok(client.post(f'{WORKLOGS}/{idea}.2/finish', json={'finished_by': 'chris@desk'}))['worklog']
    assert (finished['outcome'], finished['ended_by'], finished['state']) == ('finished', 'chris@desk', 'ended')

    promoted = ok(client.post(f'/ideas/{idea}/promote', json={'summary': 'It is done.'}))
    assert ('worklog_ended', idea) in codes(promoted['side_effects'])
    ended = ok(client.get(f'{WORKLOGS}/{idea}.1'))
    assert (ended['outcome'], [span['ended_ts'] for span in ended['spans']]) == ('promoted', [ended['ended_ts']])
    assert current(client, 's2') is None


def test_a_long_worklog_that_just_ended_leads_the_ended_list_a_client_cuts_with_a_limit(txn_api_logged_in):
    """A worklog tab reads the ended worklogs under a limit, so the one that stopped last has to survive the cut."""
    client, session = txn_api_logged_in
    long_go, short_go = (
        ok(client.post('/ideas', json={'title': title}), status.HTTP_201_CREATED)['idea']['number']
        for title in ('Rebuild the index', 'Rename the flag')
    )
    for idea in (long_go, short_go):
        ok(client.post(WORKLOGS, json={'record': idea, 'opened_by': 'chris@desk'}), status.HTTP_201_CREATED)
        ok(client.post(f'{WORKLOGS}/{idea}.1/finish', json={'finished_by': 'chris@desk'}))
    now = dt.datetime.now(dt.UTC)
    for idea, started, ended in (
        (long_go, now - dt.timedelta(days=3), now - dt.timedelta(minutes=1)),
        (short_go, now - dt.timedelta(hours=2), now - dt.timedelta(hours=1)),
    ):
        session.execute(update(models.Worklog).where(models.Worklog.record_number == idea).values(started_ts=started, ended_ts=ended))
    session.flush()

    (newest,) = ok(client.get(WORKLOGS, params={'state': 'ended', 'limit': 1}))
    assert (newest['name'], dt.datetime.fromisoformat(newest['held_until'])) == (f'{long_go}.1', now - dt.timedelta(minutes=1))


def test_a_step_is_checked_once_its_go_ends_and_the_furthest_is_its_stage(txn_api_logged_in):
    """A hold names its step, so the initiative reads which steps it went through without a session remembering to record them."""
    client, session = txn_api_logged_in
    holder = {'holder': 'claude-code/s3', 'session': 's3'}
    initiative = ok(client.post('/ideas', json={'title': 'Record the steps'}), status.HTTP_201_CREATED)['idea']['number']
    ok(client.post('/claims', json={'record': initiative, 'step': 'shape', **holder}))
    ok(client.post(f'/ideas/{initiative}/promote', json={'summary': 'Each step shows.'}))

    def read() -> tuple[str, list[tuple[str, str, str | None]]]:
        shown = ok(client.get(f'/initiatives/{initiative}'))
        return shown['stage'], [(step['step'], step['worklog'], step['session']) for step in shown['steps']]

    assert read() == ('shape', [('shape', f'{initiative}.1', 's3')])
    ok(client.post('/claims', json={'record': initiative, 'step': 'design', **holder}))
    ok(client.post('/claims', json={'record': initiative, 'step': 'preflight', **holder}))
    assert (ok(client.get(f'{WORKLOGS}/{initiative}.2'))['step'], read()[0]) == ('design', 'shape')
    ok(client.post(f'/claims/{initiative}/release', json={'released_by': 'claude-code/s3', 'step_finished': True}))
    assert read() == ('design', [('shape', f'{initiative}.1', 's3'), ('design', f'{initiative}.2', 's3')])
    assert ok(client.get(f'{WORKLOGS}/{initiative}.2'))['outcome'] == 'finished'

    # A build coordinator hands on at a phase's end with a bare release, which leaves build unchecked.
    ok(client.post('/claims', json={'record': initiative, 'step': 'build', **holder}))
    ok(client.post(f'/claims/{initiative}/release', json={'released_by': 'claude-code/s3'}))
    assert (ok(client.get(f'{WORKLOGS}/{initiative}.3'))['outcome'], read()[0]) == ('released', 'design')

    ok(client.post(WORKLOGS, json={'record': initiative, 'opened_by': 'chris', 'step': 'shape'}), status.HTTP_201_CREATED)
    ok(client.post(f'{WORKLOGS}/{initiative}.4/finish', json={'finished_by': 'chris'}))
    assert read() == ('design', [('shape', f'{initiative}.4', None), ('design', f'{initiative}.2', 's3')])

    lapsing = ok(client.post('/claims', json={'record': initiative, 'step': 'preflight', **holder}))['claim']
    lapsed = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
    held_from = lapsed - dt.timedelta(hours=1)
    session.execute(update(models.Claim).where(models.Claim.id == lapsing['id']).values(started_ts=held_from, expires_ts=lapsed))
    session.execute(update(models.Worklog).where(models.Worklog.claim_id == lapsing['id']).values(started_ts=held_from))
    session.execute(
        update(models.WorklogSpan)
        .where(models.WorklogSpan.session_id == 's3', models.WorklogSpan.ended_ts.is_(None))
        .values(started_ts=held_from)
    )
    session.flush()
    ok(client.post('/claims', json={'record': initiative, 'step': 'build', 'holder': 'claude-code/s4'}))
    ok(client.patch(f'/initiatives/{initiative}', json={'status': 'dropped', 'status_reason': 'Set aside mid-build.'}))
    listed = next(row for row in ok(client.get('/initiatives', params={'status': 'all'})) if row['number'] == initiative)
    boarded = next(
        row for row in ok(client.get('/initiatives/board', params={'status': 'all'}))['initiatives'] if row['number'] == initiative
    )
    assert (listed['stage'], [step['step'] for step in boarded['steps']]) == ('design', ['shape', 'design'])


def test_a_claim_moves_to_the_worklog_its_session_starts_or_joins_so_a_hold_and_its_release_read_the_step_under_way(txn_api_logged_in):
    """A reader matching a run's worklog against the claim's finds the step under way, not the preflight the hold opened."""
    client, session = txn_api_logged_in
    holder = {'holder': 'claude-code/s5', 'session': 's5'}
    created = ok(client.post('/initiatives', json={'summary': 'It is done.', 'name': 'Steps'}), status.HTTP_201_CREATED)
    initiative = created['initiative']['number']
    claim = ok(client.post('/claims', json={'record': initiative, 'step': 'preflight', **holder}))['claim']
    ok(client.post(f'{WORKLOGS}/{initiative}.1/finish', json={'finished_by': 'claude-code/s5'}))

    retro = {'record': initiative, 'opened_by': 'claude-code/s5', 'step': 'retro', 'session': 's5'}
    started = ok(client.post(WORKLOGS, json=retro), status.HTTP_201_CREATED)
    assert (('claim_moved_to_worklog', initiative) in codes(started['side_effects']), started['worklog']['follows']) == (
        True,
        f'{initiative}.1',
    )
    held = ok(client.post('/claims', json={'record': initiative, 'step': 'retro', **holder}))
    (already,) = (warning['message'] for warning in held['warnings'] if warning['code'] == 'already_held')
    assert (held['claim']['worklog'], f'{initiative}.2 carries step retro' in already) == (f'{initiative}.2', True)

    # A claim still on its ended preflight while its session works the retro worklog, which a join corrects.
    session.execute(update(models.Worklog).where(models.Worklog.record_number == initiative).values(claim_id=None))
    session.execute(
        update(models.Worklog).where(models.Worklog.record_number == initiative, models.Worklog.sequence == 1).values(claim_id=claim['id'])
    )
    session.flush()
    rejoined = ok(client.post(f'{WORKLOGS}/{initiative}.2/join', json={'session': 's5'}))
    assert (codes(rejoined['warnings']), codes(rejoined['side_effects'])) == (
        [('already_joined', initiative)],
        [('claim_moved_to_worklog', initiative)],
    )
    released = ok(client.post(f'/claims/{initiative}/release', json={'released_by': 'claude-code/s5'}))
    assert (released['claim']['worklog'], ok(client.get(f'{WORKLOGS}/{initiative}.2'))['outcome']) == (f'{initiative}.2', 'released')


def test_changed_since_answers_a_late_token_report_and_a_lapsed_claim_and_leaves_out_an_untouched_worklog(
    txn_api_logged_in, app_writes_the_trail
):
    """A report after a worklog ended moves the worklog and no claim. A claim that ran out moves both with no write."""
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues', 'issue_labels', 'issue_initiatives')
    bug, chore, task = (
        number(client, f'Ready {title}') for title in ('bug with high priority', 'chore with low priority', 'task without priority')
    )
    for record, name in ((bug, 's1'), (chore, 's2'), (task, 's3')):
        ok(client.post('/claims', json={'record': record, 'holder': f'claude-code/{name}', 'session': name}))
    ok(client.post(f'/claims/{bug}/release', json={'released_by': 'claude-code/s1'}))
    now = dt.datetime.now(dt.UTC)
    lapsing = models.Claim.record_number == chore
    session.execute(
        update(models.Claim).where(lapsing).values(started_ts=now - dt.timedelta(hours=3), expires_ts=now - dt.timedelta(minutes=1))
    )
    session.execute(update(models.RecordChange).values(changed_ts=now - dt.timedelta(hours=2)))
    session.flush()
    since = {'state': 'all', 'changed_since': (now - dt.timedelta(minutes=30)).isoformat()}

    def changed() -> tuple[set[str], set[int]]:
        listed = client.get(WORKLOGS, params=since)
        as_resource = client.get(WORKLOGS, params=since, headers={'Accept': RESOURCE_MEDIA_TYPE})
        for answered in (listed, as_resource):
            assert dt.datetime.fromisoformat(answered.headers['Slate-Changed-Since']) == dt.datetime.fromisoformat(since['changed_since'])
        worklogs = {worklog['name'] for worklog in ok(listed)}
        return worklogs, {claim['record_number'] for claim in ok(client.get('/claims', params=since))}

    assert changed() == ({f'{chore}.1'}, {chore})

    spent = dt.datetime.fromisoformat(ok(client.get(f'{WORKLOGS}/{bug}.1'))['spans'][0]['started_ts'])
    moment = {'key': 'msg_late', 'spent_ts': spent.isoformat(), 'model': 'claude-opus-5-5', 'amounts': {'output': 90}}
    ok(client.put('/sessions/s1/amounts', json={'host': 'desk', 'moments': [moment]}))
    assert changed() == ({f'{bug}.1', f'{chore}.1'}, {chore})


def test_changed_since_follows_every_table_that_the_views_read(txn_api_logged_in):
    """Each table that a worklog's or a claim's view selects from is named by a part, or listed as moving with one that is."""
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues', 'issue_labels', 'issue_initiatives')
    bug = number(client, 'Ready bug with high priority')
    ok(client.post('/claims', json={'record': bug, 'holder': 'claude-code/s1', 'session': 's1'}))
    ok(client.post(f'/claims/{bug}/wait', json={'holder': 'claude-code/s1', 'waiting_on': 'a merge'}))
    ok(client.put(f'/documents/{bug}/plan', json={'body': 'The plan.', 'kind': 'plan', 'session': 's1'}), status.HTTP_201_CREATED)
    ok(client.post(f'{WORKLOGS}/{bug}.1/links', json={'kind': 'commit', 'ref': 'abc123', 'linked_by': 'claude-code/s1'}))
    session.expire_all()
    now = dt.datetime.now(dt.UTC)
    read: dict[str, set[str]] = {'worklogs': set(), 'claims': set()}

    def reading(view: str):
        def note(_connection, _cursor, statement, *_):
            read[view] |= set(re.findall(r'\b(?:FROM|JOIN)\s+([a-z_]+)', statement))

        return note

    for view, parts in (('worklogs', worklog_parts(now, now)), ('claims', claim_parts(now, now))):
        note = reading(view)
        event.listen(session.connection(), 'before_cursor_execute', note)
        if view == 'worklogs':
            worklog_views(session, list(session.scalars(select(models.Worklog).options(*WORKLOG_LOAD_OPTIONS))), now)
        else:
            claims_on_records(session, list(session.scalars(select(models.Claim))), now)
        event.remove(session.connection(), 'before_cursor_execute', note)
        followed = {table for part in parts for table in part.tables} | set(MOVED_WITH)
        assert read[view] - followed == set(), f'{view} read tables that changed_since follows no write to'
