"""`GET /queue` takes the current phase of each active pursuit's roadmap ahead of the placed score."""

import datetime as dt

from fastapi import status

from tests.util import place_scores
from tests.util import show_status_and_response


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def created(client, path: str, body: dict) -> dict:
    return ok(client.post(path, json=body), status.HTTP_201_CREATED)


def free_issue(client, title: str, *waits_on: int) -> int:
    number = created(client, '/issues', {'autofix': False, 'title': title})['issue']['number']
    for waited in waits_on:
        created(client, f'/issues/{number}/dependencies', {'depends_on': waited})
    return number


def draw_output(client, pursuit: int, tokens: int) -> None:
    """A worklog on an initiative in the pursuit, spending `tokens` of output, so the focus reads the pursuit's usage."""
    initiative = created(client, '/initiatives', {'name': f'Spend in {pursuit}', 'summary': 'It spends.', 'pursuits': [pursuit]})
    name = f'spent-{pursuit}'
    worklog = created(
        client, '/worklogs', {'record': initiative['initiative']['number'], 'opened_by': f'claude-code/{name}', 'session': name}
    )
    moment = {
        'key': name,
        'spent_ts': worklog['worklog']['spans'][0]['started_ts'],
        'model': 'claude-opus-5-5',
        'amounts': {'output': tokens},
    }
    ok(client.put(f'/sessions/{name}/amounts', json={'moments': [moment]}))


def placed(client, numbers: list[int]) -> list[tuple[int, str]]:
    """Each of `numbers` that the queue lists, in its order, with what placed it."""
    return [(row['number'], row['placed_by']) for row in ok(client.get('/queue'))['queue'] if row['number'] in numbers]


def test_each_active_roadmaps_current_phase_sorts_ahead_of_the_score_by_focus_then_by_the_work_waiting_on_it(txn_api_logged_in):
    """A's first phase holds two issues, and three issues of its second phase wait on them: two on the first, one on the second.

    A holds a quarter of the focus and B the rest, and each drew the same cost, so B's current phase sorts first.
    """
    client, session = txn_api_logged_in
    ok(client.put('/weights', json={'file': 'cost:\n  unit: output-equivalents\n  basis: a test\n  kinds:\n    output: 1.0\n'}))
    a, b = (
        created(client, '/pursuits', {'name': name, 'summary': f'{name} holds'})['pursuit']['number'] for name in ('Warehouse', 'Security')
    )
    until = (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=7)).isoformat()
    ok(client.put('/focus', json={'statement': 'Security first', 'until_date': until, 'shares': [{'pursuit': a, 'share': 0.25}]}))
    for pursuit in (a, b):
        draw_output(client, pursuit, 10)

    most_waited, less_waited = free_issue(client, 'Load the events'), free_issue(client, 'Load the sessions')
    gated = free_issue(client, 'Model the events', most_waited)
    later = [gated, free_issue(client, 'Report on the events', gated), free_issue(client, 'Model the sessions', less_waited)]
    later_ready, outside = free_issue(client, 'Pick a dashboard'), free_issue(client, 'Rotate the keys')
    security_now, security_next = free_issue(client, 'Audit the logins'), free_issue(client, 'Lock the logins')
    place_scores(session, {most_waited: 1, less_waited: 2, later_ready: 8, outside: 9, security_now: 0.5, security_next: 0.1})
    phases = {
        a: [('the events land', [most_waited, less_waited]), ('the warehouse reports', [*later, later_ready])],
        b: [('the logins are audited', [security_now]), ('the logins lock', [security_next])],
    }
    for pursuit, its_phases in phases.items():
        body = {'version': 0, 'phases': [{'ends_when': ends_when, 'records': records} for ends_when, records in its_phases]}
        ok(client.put(f'/pursuits/{pursuit}/roadmap', json=body))

    shown = [security_now, most_waited, less_waited, outside, later_ready, security_next]
    assert placed(client, shown) == [
        (security_now, 'roadmap'),
        (most_waited, 'roadmap'),
        (less_waited, 'roadmap'),
        (outside, 'own'),
        (later_ready, 'own'),
        (security_next, 'own'),
    ]

    ok(client.patch(f'/issues/{security_now}', json={'status': 'completed'}))
    assert placed(client, shown) == [
        (security_next, 'roadmap'),
        (most_waited, 'roadmap'),
        (less_waited, 'roadmap'),
        (outside, 'own'),
        (later_ready, 'own'),
    ]

    # A someday pursuit's roadmap and a completed one's place nothing, so the placed score orders every record again.
    ok(client.patch(f'/pursuits/{a}', json={'status': 'someday'}))
    ok(client.patch(f'/pursuits/{b}', json={'status': 'completed'}))
    assert placed(client, shown) == [
        (outside, 'own'),
        (later_ready, 'own'),
        (less_waited, 'own'),
        (most_waited, 'own'),
        (security_next, 'own'),
    ]
