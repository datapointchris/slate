import datetime as dt

from fastapi import status
from sqlalchemy import update

from slate import models
from tests.util import check_step
from tests.util import show_status_and_response


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def created(client, path, json) -> dict:
    return ok(client.post(path, json=json), status.HTTP_201_CREATED)


def numbers(rows: list[dict]) -> list[int]:
    return [row['number'] for row in rows]


def a_pursuit(client, name='Data Warehouse') -> dict:
    return created(client, '/pursuits', {'name': name, 'summary': 'All data flows through the warehouse'})['pursuit']


def test_an_initiative_placed_in_a_pursuit_lends_it_to_its_issues_and_every_list_narrows_on_it(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)
    named = {'number': pursuit['number'], 'name': 'Data Warehouse'}
    initiative = created(client, '/initiatives', {'name': 'Load the events', 'summary': 'Every event lands in a table'})['initiative']
    check_step(client, initiative['number'], 'preflight')
    inside = created(client, '/issues', {'title': 'Write the loader', 'initiative': initiative['number']})['issue']
    created(client, '/issues', {'title': 'Elsewhere', 'autofix': False})
    idea = created(client, '/ideas', {'title': 'Model the sessions', 'pursuits': [pursuit['number']]})['idea']

    edited = ok(client.patch(f'/initiatives/{initiative["number"]}', json={'pursuits': [pursuit['number']]}))['initiative']
    assert edited['pursuits'] == [named]
    assert ok(client.get(f'/issues/{inside["number"]}'))['pursuits'] == [named]

    for ref in (pursuit['number'], 'Data Warehouse'):
        assert numbers(ok(client.get('/issues', params={'pursuit': ref}))) == [inside['number']]
    assert numbers(ok(client.get('/initiatives', params={'pursuit': pursuit['number']}))) == [initiative['number']]
    assert numbers(ok(client.get('/ideas', params={'pursuit': pursuit['number']}))) == [idea['number']]
    queued = ok(client.get('/queue', params={'pursuit': pursuit['number']}))
    assert sorted(numbers(queued['queue'])) == sorted([inside['number'], idea['number']])
    board = ok(client.get('/initiatives/board'))['initiatives']
    assert [row['pursuits'] for row in board] == [[named]]

    listed = ok(client.get('/pursuits'))
    assert [(row['name'], numbers(row['initiatives']), numbers(row['ideas'])) for row in listed] == [
        ('Data Warehouse', [initiative['number']], [idea['number']])
    ]
    shown = ok(client.get(f'/records/{pursuit["number"]}'))
    assert (shown['kind'], shown['record']['name']) == ('pursuit', 'Data Warehouse')


def test_a_pursuit_carries_the_command_that_measures_it_until_an_edit_clears_it(txn_api_logged_in):
    client, _ = txn_api_logged_in
    body = {'name': 'Data Warehouse', 'summary': 'All data flows through the warehouse', 'measure': 'warehouse-coverage --json'}
    pursuit = created(client, '/pursuits', body)['pursuit']
    assert pursuit['measure'] == 'warehouse-coverage --json'

    ok(client.patch(f'/pursuits/{pursuit["number"]}', json={'measure': 'warehouse-coverage --since 7d'}))
    assert [row['measure'] for row in ok(client.get('/pursuits'))] == ['warehouse-coverage --since 7d']
    assert ok(client.patch(f'/pursuits/{pursuit["number"]}', json={'measure': None}))['pursuit']['measure'] is None


def test_a_number_naming_no_pursuit_is_refused_naming_the_active_ones(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)
    initiative = created(client, '/initiatives', {'name': 'Load the events', 'summary': 'Every event lands in a table'})['initiative']

    response = client.patch(f'/initiatives/{initiative["number"]}', json={'pursuits': [initiative['number']]})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(response)
    assert f'#{initiative["number"]} names no pursuit' in response.json()['message']
    assert f'#{pursuit["number"]} Data Warehouse' in response.json()['message']

    filtered = client.get('/issues', params={'pursuit': 'Data Warehose'})
    assert filtered.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(filtered)
    assert 'Near what was typed: Data Warehouse' in filtered.json()['message']


def test_a_pursuit_holds_no_claim_and_no_place_in_the_queue(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)

    held = client.post('/claims', json={'record': pursuit['number'], 'holder': 'claude-code/test'})
    assert held.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(held)
    assert ok(client.get('/claims', params={'record': pursuit['number']})) == []
    assert pursuit['number'] not in numbers(ok(client.get('/queue'))['queue'])


def test_a_membership_reads_as_a_change_of_both_records_under_the_pursuits_name(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)
    initiative = created(client, '/initiatives', {'name': 'Load the events', 'summary': 'Every event lands in a table'})['initiative']
    ok(client.patch(f'/initiatives/{initiative["number"]}', json={'pursuits': [pursuit['number']]}))
    ok(client.patch(f'/pursuits/{pursuit["number"]}', json={'name': 'Warehouse'}))

    def joins(number: int) -> list[dict]:
        return [row['referenced_names'] for row in ok(client.get(f'/records/{number}/changes')) if row['table_name'] == 'record_pursuits']

    assert joins(initiative['number']) == joins(pursuit['number']) == [{'pursuit_id': {'new': 'Warehouse'}}]


def test_a_finished_pursuit_hides_and_takes_no_new_work(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)
    inside = created(client, '/initiatives', {'name': 'Load the events', 'summary': 'Every event lands', 'pursuits': [pursuit['number']]})
    refused = client.patch(f'/pursuits/{pursuit["number"]}', json={'status': 'dropped'})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(refused)

    completed = ok(client.patch('/pursuits/Data Warehouse', json={'status': 'completed'}))['pursuit']
    assert completed['closed_ts'] is not None
    assert ok(client.get('/pursuits')) == []
    assert numbers(ok(client.get('/pursuits', params={'status': 'all'}))) == [pursuit['number']]

    # A placing by a stale number, such as an unattended shaping run's, is refused, and a member keeps its place.
    placed = client.post('/initiatives', json={'name': 'Late', 'summary': 'Too late', 'pursuits': [pursuit['number']]})
    assert placed.status_code == status.HTTP_409_CONFLICT, show_status_and_response(placed)
    kept = {'pursuits': [pursuit['number']]}
    assert ok(client.patch(f'/initiatives/{inside["initiative"]["number"]}', json=kept))['initiative']['pursuits'] != []


def test_the_board_rolls_up_each_pursuit_and_tag_with_closes_from_initiatives_off_it_and_its_initiative_untouched_longest(
    txn_api_logged_in,
):
    """An initiative in two pursuits counts in both, and one completed inside the window still counts its closes in its pursuit."""
    client, session = txn_api_logged_in
    warehouse, security, empty = (a_pursuit(client, name) for name in ('Data Warehouse', 'Fleet Security', 'Empty'))
    created(client, '/tags', {'name': 'security', 'description': 'Credentials, roles and what an attacker reaches'})

    def initiative(name: str, pursuits: list[dict], **fields) -> int:
        body = {'name': name, 'summary': 'It is done.', 'pursuits': [d['number'] for d in pursuits], **fields}
        return created(client, '/initiatives', body)['initiative']['number']

    def issue(initiative: int, title: str) -> int:
        return created(client, '/issues', {'title': title, 'initiative': initiative})['issue']['number']

    both = initiative('Both', [warehouse, security], tags=['security'])
    stale = initiative('Stale', [warehouse])
    finished = initiative('Finished', [security])
    unplaced = initiative('Unplaced', [])
    ok(client.patch(f'/issues/{issue(both, "Closed now")}', json={'status': 'completed'}))
    issue(stale, 'Waiting')
    ok(client.patch(f'/issues/{issue(finished, "Closed last week")}', json={'status': 'completed'}))
    ok(client.patch(f'/initiatives/{finished}', json={'status': 'completed'}))
    long_ago = dt.datetime.now(dt.UTC) - dt.timedelta(days=40)
    session.execute(update(models.Initiative).where(models.Initiative.number == stale).values(created_ts=long_ago))
    session.flush()

    board = ok(client.get('/initiatives/board'))
    touched = {row['number']: dt.datetime.fromisoformat(row['touched_ts']) for row in board['initiatives']}
    assert touched[stale] == long_ago

    def rolled(rollup: dict) -> tuple:
        untouched = rollup['untouched_longest']
        return (rollup['initiative_count'], rollup['closes']['last_30d'], untouched and untouched['number'])

    pursuits = {(rollup['pursuit'] or {}).get('number'): rollup for rollup in board['pursuits']}
    assert [rollup['pursuit'] and rollup['pursuit']['name'] for rollup in board['pursuits']] == [
        'Empty',
        'Data Warehouse',
        'Fleet Security',
        None,
    ]
    assert rolled(pursuits[empty['number']]) == (0, 0, None)
    assert rolled(pursuits[warehouse['number']]) == (2, 1, stale)
    assert sorted(pursuits[warehouse['number']]['members']) == sorted([both, stale])
    assert rolled(pursuits[security['number']]) == (1, 2, both)
    assert rolled(pursuits[None]) == (1, 0, unplaced)

    tags = {rollup['tag']: rollup for rollup in board['tags']}
    assert list(tags) == ['security', None]
    assert rolled(tags['security']) == (1, 1, both)
    assert rolled(tags[None]) == (2, 1, stale)


def set_roadmap(client, pursuit: int, version: int, *phases: tuple[str, list[int]]):
    body = {'version': version, 'phases': [{'ends_when': ends_when, 'records': records} for ends_when, records in phases]}
    return client.put(f'/pursuits/{pursuit}/roadmap', json=body)


def refused(response, code: int) -> str:
    assert response.status_code == code, show_status_and_response(response)
    return response.json()['message']


def phase_numbers(roadmap: dict) -> list[list[int]]:
    return [numbers(phase['records']) for phase in roadmap['phases']]


def test_a_roadmap_set_whole_orders_ideas_initiatives_and_free_issues_in_phases_and_marks_each_newcomer_to_check(txn_api_logged_in):
    client, _ = txn_api_logged_in
    body = {'name': 'Homelab on k3s', 'summary': 'Every app runs on k3s', 'serves': 'workstations-and-homelab'}
    pursuit = created(client, '/pursuits', body)['pursuit']
    number = pursuit['number']
    assert (pursuit['serves'], pursuit['roadmap']) == (
        'workstations-and-homelab',
        {'pursuit': number, 'version': 0, 'current_phase': None, 'measure_holds': None, 'phases': []},
    )
    refuse_sentence = client.patch(f'/pursuits/{number}', json={'serves': 'Workstations hold the CLIs'})
    assert refuse_sentence.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(refuse_sentence)

    nodes = created(client, '/initiatives', {'name': 'One node shape', 'summary': 'Every CI job runs on one node shape'})['initiative'][
        'number'
    ]
    runner = created(client, '/issues', {'title': 'Pin the runner image', 'autofix': False})['issue']['number']
    deploys = created(client, '/initiatives', {'name': 'Flux deploys', 'summary': 'Every app deploys through Flux', 'pursuits': [number]})
    deploys = deploys['initiative']['number']
    naming = created(client, '/ideas', {'title': 'Name nodes for what they do'})['idea']['number']

    phases = (
        ('every CI job runs on one identical node shape', [runner, nodes]),
        ('every app deploys one way, through Flux', [naming, deploys]),
    )
    written = ok(set_roadmap(client, number, 0, *phases))
    effects = {(effect['code'], effect['record']) for effect in written['side_effects']}
    assert {('pursuit_joined', record) for record in (nodes, runner, naming)} <= effects
    assert {('check_requested', record) for record in (nodes, runner, deploys)} <= effects
    assert ('check_requested', naming) not in effects

    roadmap = ok(client.get(f'/pursuits/{number}/roadmap'))
    assert (roadmap['version'], roadmap['current_phase'], phase_numbers(roadmap)) == (
        1,
        1,
        [sorted([nodes, runner]), sorted([naming, deploys])],
    )
    assert [record['kind'] for record in roadmap['phases'][1]['records']] == ['initiative', 'idea']
    listed = ok(client.get('/pursuits'))[0]
    assert (listed['roadmap'], numbers(listed['issues']), listed['serves']) == (roadmap, [runner], 'workstations-and-homelab')

    repeated = ok(set_roadmap(client, number, 0, *phases))
    assert (repeated['pursuit']['roadmap'], repeated['side_effects']) == (roadmap, [])
    refused(set_roadmap(client, number, 0, *phases[:1]), status.HTTP_409_CONFLICT)

    ok(client.patch(f'/issues/{runner}', json={'status': 'completed'}))
    ok(client.patch(f'/initiatives/{nodes}', json={'status': 'completed'}))
    closed = ok(client.get(f'/pursuits/{number}/roadmap'))
    assert ([phase['is_closed'] for phase in closed['phases']], closed['current_phase']) == ([True, False], 2)

    left = ok(set_roadmap(client, number, 1, ('every app deploys one way, through Flux', [deploys])))
    assert {('roadmap_entry_left', record) for record in (nodes, runner, naming)} <= {
        (e['code'], e['record']) for e in left['side_effects']
    }
    assert phase_numbers(left['pursuit']['roadmap']) == [[deploys]]
    assert numbers(left['pursuit']['ideas']) == [naming]


def test_a_roadmap_refuses_a_record_another_holds_an_issue_in_an_initiative_and_a_new_entry_in_a_finished_pursuit(txn_api_logged_in):
    client, _ = txn_api_logged_in
    first, second = (a_pursuit(client, name)['number'] for name in ('First', 'Second'))
    initiative = created(client, '/initiatives', {'name': 'Load the events', 'summary': 'Every event lands in a table'})['initiative'][
        'number'
    ]
    inside = created(client, '/issues', {'title': 'Write the loader', 'initiative': initiative})['issue']['number']
    ok(set_roadmap(client, first, 0, ('the events land', [initiative])))

    assert f'pursuit #{first}' in refused(set_roadmap(client, second, 0, ('done', [initiative])), status.HTTP_409_CONFLICT)
    assert f'#{initiative}' in refused(set_roadmap(client, second, 0, ('done', [inside])), status.HTTP_422_UNPROCESSABLE_CONTENT)
    refused(set_roadmap(client, second, 0, ('done', [second])), status.HTTP_422_UNPROCESSABLE_CONTENT)

    late = created(client, '/initiatives', {'name': 'Late', 'summary': 'Too late'})['initiative']['number']
    ok(client.patch(f'/pursuits/{second}', json={'status': 'completed'}))
    refused(set_roadmap(client, second, 0, ('done', [late])), status.HTTP_409_CONFLICT)
    assert ok(client.get(f'/pursuits/{second}/roadmap'))['measure_holds'] is True


def test_an_issue_joining_an_initiative_leaves_its_roadmap_and_a_fold_carries_a_place_only_to_a_record_in_none(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)['number']
    free = created(client, '/issues', {'title': 'Write the loader', 'autofix': False})['issue']['number']
    early, later = (created(client, '/ideas', {'title': title})['idea']['number'] for title in ('Model the sessions', 'Model the runs'))
    target = created(client, '/initiatives', {'name': 'Load the events', 'summary': 'Every event lands in a table'})['initiative']['number']
    ok(set_roadmap(client, pursuit, 0, ('the loader runs', [free, early]), ('the sessions are modeled', [later])))

    joined = ok(client.patch(f'/issues/{free}', json={'initiative': target}))
    assert [effect['code'] for effect in joined['warnings']] == ['pursuits_dropped']
    assert (ok(client.get(f'/pursuits/{pursuit}/roadmap'))['version'], phase_numbers(ok(client.get(f'/pursuits/{pursuit}/roadmap')))) == (
        2,
        [[early], [later]],
    )

    carried = ok(client.post(f'/ideas/{later}/fold', json={'into': target, 'holder': 'claude-code/fold'}))
    assert 'roadmap_entry_moved' in {effect['code'] for effect in carried['side_effects']}
    dropped = ok(client.post(f'/ideas/{early}/fold', json={'into': target, 'holder': 'claude-code/fold'}))
    assert [effect['code'] for effect in dropped['warnings'] if effect['code'].startswith('roadmap')] == ['roadmap_entry_dropped']
    roadmap = ok(client.get(f'/pursuits/{pursuit}/roadmap'))
    assert (roadmap['version'], phase_numbers(roadmap), roadmap['current_phase']) == (4, [[], [target]], 2)


def test_deleting_a_record_in_a_roadmap_warns_of_its_place_and_moves_the_roadmap_version(txn_api_logged_in):
    client, _ = txn_api_logged_in
    pursuit = a_pursuit(client)['number']
    idea = created(client, '/ideas', {'title': 'Model the sessions'})['idea']['number']
    ok(set_roadmap(client, pursuit, 0, ('the sessions are modeled', [idea])))

    deleted = ok(client.delete(f'/ideas/{idea}'))
    assert [effect['code'] for effect in deleted['warnings']] == ['roadmap_entry_dropped']
    roadmap = ok(client.get(f'/pursuits/{pursuit}/roadmap'))
    assert (roadmap['version'], phase_numbers(roadmap)) == (2, [[]])
