"""An upkeep pass reads each change once, judges what slate computed, and leaves alone what a person or a claim holds."""

from fastapi import status
from sqlalchemy import text
from sqlalchemy.orm import Session

from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.upkeep_pass_header import UPKEEP_PASS_HEADER
from slate.services.estimate_fit import FIT_LINE_LABEL
from slate.services.upkeep_passes import finding_records
from tests.api.get_route_reads import statements_sent
from tests.util import show_status_and_response

PERSON = OIDCIdentity(subject='person-subject', client_id='slate-cli-test', username='river')
AGENT = ScopedClient(
    client_id='slate-svc-upkeep',
    scopes=frozenset(
        {
            'slate.records.read',
            'slate.records.plan',
            'slate.records.recheck',
            'slate.records.judge',
            'slate.upkeep.run',
            'slate.initiatives.fold',
        }
    ),
)
AGENT_SESSION = 'upkeep-agent-session'
TRACEPARENT = '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01'


def under(session: str | None = None, upkeep: int | None = None) -> dict[str, str]:
    headers = {'traceparent': TRACEPARENT}
    if session is not None:
        headers['baggage'] = f'fleet.session.id={session}'
    if upkeep is not None:
        headers[UPKEEP_PASS_HEADER] = str(upkeep)
    return headers


def ok(response) -> dict:
    assert response.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED), show_status_and_response(response)
    return response.json()


def refused(response, code: str) -> dict:
    assert response.status_code == status.HTTP_409_CONFLICT, show_status_and_response(response)
    assert response.json()['code'] == code, show_status_and_response(response)
    return response.json()


def file(
    client, title: str, headers: dict[str, str] | None = None, repo: str | None = None, paths: list[str] | None = None, **fields
) -> int:
    """File an issue, declaring `repo` with `paths` as its one footprint member where a repo is given."""
    footprint = {'footprint': [{'repo': repo, 'paths': paths or []}]} if repo else {}
    return ok(client.post('/issues', json={'autofix': False, 'title': title, **footprint, **fields}, headers=headers or under()))['issue'][
        'number'
    ]


def opened(api) -> dict:
    return ok(api.call_as(AGENT).post('/upkeep/passes', headers=under(AGENT_SESSION)))['brief']


def as_agent(api, method: str, path: str, upkeep: int, **body):
    return api.call_as(AGENT).request(method, path, json=body or None, headers=under(AGENT_SESSION, upkeep))


def finished(api, upkeep: int) -> dict:
    return ok(api.call_as(AGENT).post(f'/upkeep/passes/{upkeep}/finish', headers=under(AGENT_SESSION)))['summary']


def ids(findings: list[dict]) -> list[int]:
    return [finding['id'] for finding in findings]


def numbers(findings: list[dict]) -> list[list[int]]:
    return [sorted(finding['numbers']) for finding in findings]


def of_kind(brief: dict, kind: str) -> list[dict]:
    return [finding for finding in brief['findings'] if finding['kind'] == kind]


def owed_of_kind(brief: dict, kind: str) -> list[dict]:
    return [finding for finding in brief['owed'] if finding['kind'] == kind]


def test_an_upkeep_pass_reads_each_change_once_and_skips_only_its_stamped_writes(committed_api):
    person = committed_api.call_as(PERSON)
    first = file(person, 'Retry the upload when the network drops', repo='sync', paths=['src/upload.py'])
    waiting = ok(person.get('/upkeep/pending'))
    assert (waiting['waiting'], waiting['waiting_records'], waiting['filings']) == (False, 1, 1)

    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    assert [change['number'] for change in brief['changes']] == [first]
    ok(as_agent(committed_api, 'PATCH', f'/issues/{first}', upkeep, acceptance='An upload resumes after the network returns'))
    second = file(committed_api.call_as(PERSON), 'Log each dropped connection', repo='sync')
    finished(committed_api, upkeep)

    assert ok(committed_api.client.get('/upkeep/pending'))['filings'] == 1
    assert [change['number'] for change in opened(committed_api)['changes']] == [second]


def test_a_pass_has_work_once_20_records_wait_or_one_has_waited_12_hours(committed_api):
    person = committed_api.call_as(PERSON)
    filed = file(person, 'Trim log line 0', repo='sync')
    assert ok(person.get('/upkeep/pending'))['waiting'] is False
    with committed_api.engine.begin() as connection:
        connection.execute(text("UPDATE issues SET created_ts = created_ts - interval '13 hours' WHERE number = :n"), {'n': filed})
    assert ok(person.get('/upkeep/pending'))['waiting'] is True

    finished(committed_api, opened(committed_api)['upkeep_pass']['id'])
    person = committed_api.call_as(PERSON)
    for n in range(1, 20):
        file(person, f'Trim log line {n}', repo='sync')
    waiting = ok(person.get('/upkeep/pending'))
    assert (waiting['waiting'], waiting['waiting_records']) == (True, 20)


def test_a_lapsed_pass_cannot_write_or_finish_and_the_next_finish_takes_its_writes_and_undo(committed_api):
    filed = file(committed_api.call_as(PERSON), 'Cache the parsed schema', repo='api')
    upkeep = opened(committed_api)['upkeep_pass']['id']
    assert refused(committed_api.client.post('/upkeep/passes', headers=under(AGENT_SESSION)), 'upkeep_pass_open')['upkeep_pass'] == upkeep
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, acceptance='The schema parses once a run'))

    with committed_api.engine.begin() as connection:
        connection.execute(text("UPDATE upkeep_passes SET lease_until_ts = now() - interval '1 minute' WHERE id = :id"), {'id': upkeep})
    refused(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, acceptance='It parses once'), 'upkeep_pass_lapsed')
    refused(committed_api.client.post(f'/upkeep/passes/{upkeep}/finish'), 'upkeep_pass_lapsed')

    reopened = ok(committed_api.client.post('/upkeep/passes', headers=under(AGENT_SESSION)))
    assert [warning['code'] for warning in reopened['warnings']] == ['upkeep_pass_abandoned']
    ended = refused(committed_api.client.post(f'/upkeep/passes/{upkeep}/finish'), 'upkeep_pass_ended')
    assert ended['state'] == 'abandoned'
    other = ScopedClient(client_id='slate-svc-other', scopes=AGENT.scopes)
    stranger = committed_api.call_as(other).patch(
        f'/issues/{filed}', json={'acceptance': 'It parses once'}, headers=under('other-session', reopened['brief']['upkeep_pass']['id'])
    )
    refused(stranger, 'upkeep_pass_not_yours')

    credited = reopened['brief']['upkeep_pass']['id']
    assert [(write['number'], write['fields']) for write in finished(committed_api, credited)['writes']] == [
        (filed, ['acceptance', 'updated_ts'])
    ]
    person = committed_api.call_as(PERSON)
    assert person.post(f'/upkeep/passes/{upkeep}/undo', headers=under()).status_code == status.HTTP_409_CONFLICT
    undone = ok(person.post(f'/upkeep/passes/{credited}/undo', headers=under()))
    assert [(field['number'], field['field'], field['outcome']) for field in undone['fields']] == [(filed, 'acceptance', 'written_back')]


def test_a_persons_reversal_holds_against_upkeep_and_a_sessions_filing_does_not(committed_api):
    person = committed_api.call_as(PERSON)
    filed = file(person, 'Cache the parsed schema', headers=under('person-session'), repo='api', paths=['src/schema.py'])
    upkeep = opened(committed_api)['upkeep_pass']['id']
    ok(
        as_agent(
            committed_api, 'PATCH', f'/issues/{filed}', upkeep, footprint=[{'repo': 'api', 'paths': ['src/schema.py', 'src/cache.py']}]
        )
    )
    ok(
        committed_api.call_as(PERSON).patch(
            f'/issues/{filed}', json={'footprint': [{'repo': 'api', 'paths': ['src/schema.py']}]}, headers=under()
        )
    )
    finished(committed_api, upkeep)

    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    assert [(hold['number'], hold['field'], hold['written_by']) for hold in brief['held_by_person']] == [(filed, 'paths', 'river')]
    held = refused(
        as_agent(
            committed_api, 'PATCH', f'/issues/{filed}', upkeep, footprint=[{'repo': 'api', 'paths': ['src/schema.py', 'src/cache.py']}]
        ),
        'upkeep_held_by_person',
    )
    assert (held['record'], held['field']) == (filed, 'paths')
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, acceptance='The schema parses once a run'))


def test_a_live_claim_holds_its_record_against_an_upkeep_edit_and_a_fold_of_its_plan(committed_api):
    person = committed_api.call_as(PERSON)
    filed = file(person, 'Cache the parsed schema', repo='api', paths=['src/schema.py'])
    ok(person.post('/claims', json={'record': filed, 'holder': 'claude-code/worker', 'session': 'worker'}, headers=under('worker')))

    brief = opened(committed_api)
    assert [(held['number'], held['holder']) for held in brief['held_by_claim']] == [(filed, 'claude-code/worker')]
    held = refused(
        as_agent(
            committed_api, 'PATCH', f'/issues/{filed}', brief['upkeep_pass']['id'], footprint=[{'repo': 'api', 'paths': ['src/cache.py']}]
        ),
        'upkeep_held_by_claim',
    )
    assert held['record'] == filed

    plan = ok(person.post('/initiatives', json={'name': 'Cache what parses', 'summary': 'It is done.'}, headers=under()))['initiative']
    into = ok(person.post('/initiatives', json={'name': 'Parse faster', 'summary': 'It is done.'}, headers=under()))['initiative']
    ok(person.patch(f'/issues/{filed}', json={'initiative': plan['number']}, headers=under()))
    folding = as_agent(committed_api, 'POST', f'/initiatives/{plan["number"]}/fold', brief['upkeep_pass']['id'], into=into['number'])
    assert refused(folding, 'upkeep_held_by_claim')['record'] == filed
    assert ok(person.get(f'/issues/{filed}'))['initiative']['number'] == plan['number']


def test_an_unsettled_finding_heads_the_next_brief_and_leave_settles_it(committed_api):
    person = committed_api.call_as(PERSON)
    file(person, 'Retry the upload when the network drops', repo='sync')
    file(person, 'Retry the upload when the network drops out', repo='sync')
    brief = opened(committed_api)
    (duplicate,) = of_kind(brief, 'duplicate')
    assert duplicate['id'] in ids(finished(committed_api, brief['upkeep_pass']['id'])['owed'])

    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    assert (duplicate['id'] in ids(brief['owed']), of_kind(brief, 'duplicate')) == (True, [])
    left = ok(
        committed_api.client.post(
            f'/upkeep/passes/{upkeep}/leave',
            json={'findings': [duplicate['id']], 'note': 'one retries, the other gives up'},
            headers=under(AGENT_SESSION),
        )
    )
    assert [(finding['state'], finding['note']) for finding in left['left']] == [('left', 'one retries, the other gives up')]
    assert [finding['id'] for finding in finished(committed_api, upkeep)['left']] == [duplicate['id']]
    assert duplicate['id'] not in ids(opened(committed_api)['owed'])


def test_an_incoming_filing_stays_owed_until_it_is_checked_or_accepted(committed_api):
    filed = file(committed_api.call_as(PERSON), 'Retry the upload when the network drops', repo='sync', status='incoming')
    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    (finding,) = of_kind(brief, 'due')
    refused(
        as_agent(committed_api, 'POST', f'/upkeep/passes/{upkeep}/leave', upkeep, findings=[finding['id']]),
        'upkeep_due_finding_needs_a_check',
    )
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, title='Retry an upload that the network drops'))
    assert finding['id'] in ids(finished(committed_api, upkeep)['owed'])

    with committed_api.engine.begin() as connection:
        connection.execute(text("UPDATE upkeep_findings SET state = 'left', settled_ts = now(), settled_pass_id = :id"), {'id': upkeep})
    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    assert numbers(of_kind(brief, 'due')) == [[filed]]
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, status='open'))
    assert numbers(finished(committed_api, upkeep)['written']) == [[filed]]


def test_a_due_record_two_passes_leave_unchecked_is_set_aside(committed_api):
    filed = file(committed_api.call_as(PERSON), 'Retry the upload when the network drops', repo='sync', status='incoming')
    for _ in range(2):
        brief = opened(committed_api)
        finished(committed_api, brief['upkeep_pass']['id'])

    person = committed_api.call_as(PERSON)
    assert (ok(person.get('/upkeep/pending'))['due'], numbers(owed_of_kind(brief, 'due'))) == (0, [[filed]])
    brief = opened(committed_api)
    assert (of_kind(brief, 'due'), owed_of_kind(brief, 'due')) == ([], [])


def test_an_issue_naming_no_paths_stays_owed_until_a_pass_names_them_and_the_backlog_counts_what_is_owed(committed_api):
    person = committed_api.call_as(PERSON)
    filed = file(person, 'Retry the upload when the network drops', repo='sync')
    file(person, 'Log each dropped connection', repo='sync', paths=['src/log.py'])
    held = file(person, 'Drop the stale upload queue', repo='sync')
    ok(person.post('/claims', json={'record': held, 'holder': 'claude-code/worker', 'session': 'worker'}, headers=under('worker')))
    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    (finding,) = of_kind(brief, 'missing_paths')
    assert (finding['numbers'], finding['detail']['repo'], finding['detail']['listed_because']) == ([filed], 'sync', 'changed')
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, acceptance='An upload resumes after the network returns'))
    assert finding['id'] in ids(finished(committed_api, upkeep)['owed'])

    person = committed_api.call_as(PERSON)
    ok(person.post(f'/claims/{held}/release', json={'released_by': 'river'}, headers=under()))
    ok(person.post(f'/records/{held}/checks', json={'verdict': 'holds', 'evidence': 'The queue still grows'}))
    assert ok(person.get('/upkeep/pending'))['pathless'] == 1
    asked = ok(committed_api.call_as(AGENT).post('/upkeep/passes', json={'pathless': 1}, headers=under(AGENT_SESSION)))['brief']
    assert (ids(owed_of_kind(asked, 'missing_paths')), of_kind(asked, 'missing_paths')) == ([finding['id']], [])
    upkeep = asked['upkeep_pass']['id']
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, footprint=[{'repo': 'sync', 'paths': ['src/upload.py']}]))
    assert finding['id'] in ids(finished(committed_api, upkeep)['written'])

    asked = ok(committed_api.call_as(AGENT).post('/upkeep/passes', json={'pathless': 1}, headers=under(AGENT_SESSION)))['brief']
    assert [(found['numbers'], found['detail']['listed_because']) for found in of_kind(asked, 'missing_paths')] == [([held], 'asked')]


def test_a_pass_raises_each_due_issues_missing_paths_and_pursuit(committed_api):
    person = committed_api.call_as(PERSON)
    ok(person.post('/pursuits', json={'name': 'Sync', 'summary': 'Uploads finish'}, headers=under()))
    held = file(person, 'Drop the stale upload queue', repo='sync')
    ok(person.post('/claims', json={'record': held, 'holder': 'claude-code/worker', 'session': 'worker'}, headers=under('worker')))
    first = opened(committed_api)
    assert (of_kind(first, 'missing_paths'), of_kind(first, 'no_pursuit'), first['pursuits']) == ([], [], [])
    finished(committed_api, first['upkeep_pass']['id'])
    person = committed_api.call_as(PERSON)
    ok(person.post(f'/claims/{held}/release', json={'released_by': 'river'}, headers=under()))
    brief = opened(committed_api)
    assert numbers(of_kind(brief, 'due')) == [[held]]
    assert [
        (found['kind'], found['numbers'], found['detail']['listed_because'])
        for found in brief['findings']
        if found['kind'] in ('missing_paths', 'no_pursuit')
    ] == [
        ('missing_paths', [held], 'due'),
        ('no_pursuit', [held], 'due'),
    ]


def test_a_free_issue_in_no_pursuit_is_owed_until_a_pass_places_it(committed_api):
    person = committed_api.call_as(PERSON)
    pursuit = ok(person.post('/pursuits', json={'name': 'Sync', 'summary': 'Uploads finish'}, headers=under()))['pursuit']['number']
    filed = file(person, 'Retry the upload when the network drops', repo='sync', paths=['src/upload.py'])
    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    (finding,) = of_kind(brief, 'no_pursuit')
    assert finding['numbers'] == [filed]
    assert brief['pursuits'] == [{'number': pursuit, 'name': 'Sync', 'summary': 'Uploads finish'}]
    ok(as_agent(committed_api, 'PATCH', f'/issues/{filed}', upkeep, pursuits=[pursuit]))
    summary = finished(committed_api, upkeep)
    assert finding['id'] in ids(summary['written'])
    assert {'label': 'pursuit', 'text': f'{filed} placed in pursuit {pursuit}'} in summary['lines']


def test_a_pass_places_an_idea_in_no_pursuit_and_sizes_it_until_its_description_is_the_one_judged(committed_api):
    """The plan scope edits only an idea's pursuits. A size settles no finding and is undone with the pass.

    An edited description lists the idea again, while the size it was judged at still prices it.
    """
    person = committed_api.call_as(PERSON)
    pursuit = ok(person.post('/pursuits', json={'name': 'Sync', 'summary': 'Uploads finish'}, headers=under()))['pursuit']['number']
    title = 'Resume an upload where it stopped'
    idea = ok(person.post('/ideas', json={'title': title, 'description': 'Keep the offset.'}, headers=under()))['idea']['number']
    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    (finding,) = of_kind(brief, 'no_pursuit')
    assert (finding['numbers'], finding['detail']['kind'], [each['number'] for each in brief['pursuits']]) == ([idea], 'idea', [pursuit])
    assert brief['unsized'] == [{'number': idea, 'title': title, 'listed_because': 'unsized', 'sized': False}]

    retitled = as_agent(committed_api, 'PATCH', f'/ideas/{idea}', upkeep, title='Resume every upload', pursuits=[pursuit])
    assert retitled.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(retitled)
    ok(as_agent(committed_api, 'PATCH', f'/ideas/{idea}', upkeep, pursuits=[pursuit]))
    ok(as_agent(committed_api, 'PUT', f'/ideas/{idea}/size', upkeep, issues=1, reason='One flag on the upload command'))
    reread = ok(committed_api.call_as(AGENT).get(f'/upkeep/passes/{upkeep}/brief', headers=under(AGENT_SESSION)))
    assert [slot['sized'] for slot in reread['unsized']] == [True]
    summary = finished(committed_api, upkeep)
    assert finding['id'] in ids(summary['written'])
    assert {'label': 'sized', 'text': f'{idea} 1 issue: One flag on the upload command'} in summary['lines']

    person = committed_api.call_as(PERSON)
    ok(person.patch(f'/ideas/{idea}', json={'description': 'Keep the offset and its checksum.'}, headers=under()))
    assert ok(person.get(f'/ideas/{idea}'))['size'] == {'issues': 1, 'reason': 'One flag on the upload command', 'current': False}
    again = opened(committed_api)
    assert [(slot['number'], slot['listed_because']) for slot in again['unsized']] == [(idea, 'description_changed')]
    finished(committed_api, again['upkeep_pass']['id'])
    undone = ok(committed_api.call_as(PERSON).post(f'/upkeep/passes/{upkeep}/undo', headers=under()))
    assert {field['field'] for field in undone['fields'] if field['outcome'] == 'written_back'} >= {'size_issues', 'size_reason'}
    assert ok(committed_api.call_as(PERSON).get(f'/ideas/{idea}'))['size'] is None


def test_picking_a_plan_while_another_is_held_names_their_shared_paths(txn_api_logged_in):
    client, _ = txn_api_logged_in

    def initiative(name: str) -> int:
        return ok(client.post('/initiatives', json={'name': name, 'summary': 'It is done.'}))['initiative']['number']

    picked, held = initiative('Score the turn-end models'), initiative('Count every turn end')
    schema = 'templates/clickhouse/otel-schema.sql.j2'
    file(client, 'Add the score columns', initiative=picked, repo='deploys', paths=[schema])
    file(
        client,
        'Score the gold error lines',
        initiative=picked,
        repo='warehouse',
        paths=['transforms/models/gold/error_lines.sql'],
    )
    file(client, 'Widen the otel schema', initiative=held, repo='deploys', paths=[schema])
    file(client, 'Rebuild the gold models', initiative=held, repo='warehouse', paths=['transforms/models/gold'])
    ok(client.post('/claims', json={'record': held, 'holder': 'agent-b'}))

    shared = [
        f'deploys:{schema}',
        'warehouse:transforms/models/gold',
        'warehouse:transforms/models/gold/error_lines.sql',
    ]
    (row,) = [row for row in ok(client.get('/queue'))['queue'] if row['number'] == picked]
    assert [(overlap['number'], overlap['kind'], overlap['holder'], overlap['paths']) for overlap in row['overlaps']] == [
        (held, 'initiative', 'agent-b', shared)
    ]
    claimed = ok(client.post('/claims', json={'record': picked, 'holder': 'agent-a'}))
    (warning,) = [warning for warning in claimed['warnings'] if warning['code'] == 'claimed_overlapping_paths']
    assert warning['record'] == held
    assert all(path in warning['message'] for path in shared)


def test_an_overlap_names_the_two_issues_that_share_a_path_so_its_edge_holds_one_issue(committed_api):
    person = committed_api.call_as(PERSON)

    def initiative(name: str) -> int:
        return ok(person.post('/initiatives', json={'name': name, 'summary': 'It is done.'}, headers=under()))['initiative']['number']

    held, waiting = initiative('Count every turn end'), initiative('Score the turn-end models')
    schema = 'templates/clickhouse/otel-schema.sql.j2'
    widen = file(person, 'Widen the otel schema', initiative=held, repo='deploys', paths=[schema])
    file(person, 'Rebuild the gold models', initiative=held, repo='warehouse', paths=['transforms/models/gold'])
    columns = file(person, 'Add the score columns', initiative=waiting, repo='deploys', paths=[schema])
    others = [
        file(person, 'Score the silver error lines', initiative=waiting, repo='warehouse', paths=['transforms/models/silver']),
        file(person, 'Chart the turn-end scores', initiative=waiting, repo='dashboards', paths=['panels/turn_ends.json']),
    ]
    ok(person.post('/claims', json={'record': held, 'holder': 'claude-code/worker', 'session': 'worker'}, headers=under('worker')))

    brief = opened(committed_api)
    (overlap,) = of_kind(brief, 'overlap')
    assert overlap['numbers'] == [widen, columns]
    assert [(side['number'], side['holder'], side['held_through']) for side in overlap['detail']['issues']] == [
        (widen, 'claude-code/worker', held),
        (columns, None, None),
    ]
    assert overlap['detail']['paths'] == [f'deploys:{schema}']

    upkeep = brief['upkeep_pass']['id']
    ok(as_agent(committed_api, 'POST', f'/issues/{columns}/dependencies', upkeep, depends_on=widen))
    assert overlap['id'] in ids(finished(committed_api, upkeep)['written'])

    def resource(number: int) -> dict:
        return ok(person.get(f'/records/{number}', headers={'Accept': 'application/vnd.fleet.resource+json'}))

    assert resource(waiting)['spec']['depends_on'] == []
    assert [resource(number)['status']['is_ready'] for number in (columns, *others)] == [False, True, True]


def test_the_brief_names_a_duplicate_a_missing_edge_and_a_cluster(committed_api):
    # A description names a record as `#` and two digits or more.
    with committed_api.superuser.begin() as connection:
        connection.execute(text("SELECT setval('record_numbers', 100)"))
    person = committed_api.call_as(PERSON)
    retry = file(person, 'Retry the upload when the network drops', repo='sync')
    again = file(person, 'Retry the upload when the network drops out', repo='sync')
    fetch = file(person, 'Fetch the manifest before a sync', repo='sync')
    parse = file(person, 'Parse the manifest', repo='sync', description=f'Reads what #{fetch} fetched.')
    invoices = [
        file(person, 'Render the invoice layout', repo='web', paths=['src/invoice']),
        file(person, 'Render the invoice header', repo='web', paths=['src/invoice/header.tsx']),
        file(person, 'Render the invoice total', repo='web', paths=['src/invoice/total.tsx']),
    ]

    brief = opened(committed_api)
    assert sorted([retry, again]) in numbers(of_kind(brief, 'duplicate'))
    assert [finding['numbers'] for finding in of_kind(brief, 'missing_edge')] == [[parse, fetch]]
    assert numbers(of_kind(brief, 'cluster')) == [invoices]


def test_the_brief_holds_each_record_its_findings_name_read_in_one_statement(committed_api):
    person = committed_api.call_as(PERSON)
    plan = ok(person.post('/initiatives', json={'name': 'Sync the uploads', 'summary': 'An upload outlives a drop.'}, headers=under()))
    initiative = plan['initiative']['number']
    retry = file(person, 'Retry the upload when the network drops', repo='sync', initiative=initiative, description='Retry it three times.')
    again = file(person, 'Retry the upload when the network drops out', repo='sync')

    brief = opened(committed_api)
    assert sorted([retry, again]) in numbers(of_kind(brief, 'duplicate'))
    held = {record['number']: record for record in brief['finding_records']}
    assert {key: held[retry][key] for key in ('kind', 'title', 'summary', 'description', 'initiative')} == {
        'kind': 'issue',
        'title': 'Retry the upload when the network drops',
        'summary': None,
        'description': 'Retry it three times.',
        'initiative': initiative,
    }
    assert held[again]['initiative'] is None
    assert brief['finding_records_missing'] == []

    gone = 999_999
    with Session(committed_api.engine) as session:
        session.connection()
        with statements_sent(committed_api.engine) as sent:
            records, missing = finding_records(session, [retry, initiative, gone])
    assert len(sent) == 1
    assert [(record.number, record.kind, record.summary) for record in records] == [
        (initiative, 'initiative', 'An upload outlives a drop.'),
        (retry, 'issue', None),
    ]
    assert missing == [gone]


def test_undo_writes_back_only_what_still_holds_and_holds_each_field_it_wrote(committed_api):
    person = committed_api.call_as(PERSON)
    kept = file(person, 'Cache the parsed schema', repo='api', paths=['src/schema.py'])
    moved = file(person, 'Cache the parsed routes', repo='api', paths=['src/routes.py'])
    upkeep = opened(committed_api)['upkeep_pass']['id']
    ok(as_agent(committed_api, 'PATCH', f'/issues/{kept}', upkeep, footprint=[{'repo': 'api', 'paths': ['src/schema.py', 'src/cache.py']}]))
    ok(
        as_agent(
            committed_api, 'PATCH', f'/issues/{moved}', upkeep, footprint=[{'repo': 'api', 'paths': ['src/routes.py', 'src/cache.py']}]
        )
    )
    ok(as_agent(committed_api, 'POST', f'/issues/{moved}/dependencies', upkeep, depends_on=kept))
    summary = finished(committed_api, upkeep)
    assert [(write['table'], write['number']) for write in summary['writes']] == [
        ('footprint_members', kept),
        ('footprint_members', moved),
        ('issue_dependencies', moved),
    ]
    assert [(line['label'], line['text']) for line in summary['lines'] if line['label'] != FIT_LINE_LABEL] == [
        ('edited', f'{kept} paths in api'),
        ('edited', f'{moved} paths in api'),
        ('edge', f'{moved} waits on {kept}'),
    ]
    assert summary['undo'] == f'slate upkeep undo {upkeep}'
    person = committed_api.call_as(PERSON)
    ok(person.patch(f'/issues/{moved}', json={'footprint': [{'repo': 'api', 'paths': ['src/router.py']}]}, headers=under()))

    assert committed_api.call_as(AGENT).post(f'/upkeep/passes/{upkeep}/undo').status_code == status.HTTP_403_FORBIDDEN
    undone = ok(committed_api.call_as(PERSON).post(f'/upkeep/passes/{upkeep}/undo', headers=under()))
    outcomes = {(field['number'], field['table'], field['field'], field['outcome']) for field in undone['fields']}
    assert outcomes == {
        (kept, 'footprint_members', 'paths', 'written_back'),
        (moved, 'footprint_members', 'paths', 'moved_since'),
        (moved, 'issue_dependencies', '*', 'written_back'),
    }
    issue = ok(person.get(f'/issues/{kept}'))
    moved_issue = ok(person.get(f'/issues/{moved}'))
    assert (issue['footprint'][0]['paths'], moved_issue['footprint'][0]['paths']) == (['src/schema.py'], ['src/router.py'])

    again = opened(committed_api)['upkeep_pass']['id']
    refused(
        as_agent(committed_api, 'PATCH', f'/issues/{kept}', again, footprint=[{'repo': 'api', 'paths': ['src/schema.py', 'src/cache.py']}]),
        'upkeep_held_by_person',
    )


def test_an_initiative_fold_moves_its_issues_and_refuses_a_shaped_one(committed_api):
    person = committed_api.call_as(PERSON)

    def initiative(name: str) -> int:
        return ok(person.post('/initiatives', json={'name': name, 'summary': 'It is done.'}, headers=under()))['initiative']['number']

    folded, into, shaped = initiative('Resume uploads'), initiative('Sync uploads'), initiative('Sync protocol')
    issues = [file(person, title, initiative=folded) for title in ('Resume a dropped upload', 'Retry a failed chunk')]
    ok(person.put(f'/documents/{folded}/plan', json={'body': '1. Resume', 'kind': 'plan'}, headers=under()))
    ok(person.put(f'/documents/{into}/plan', json={'body': '1. Sync', 'kind': 'plan'}, headers=under()))
    for record, sketch in ((folded, b'resume sketch'), (into, b'sync sketch')):
        ok(person.put(f'/artifacts/{record}/sketch', content=sketch, headers={'Content-Type': 'image/png', **under()}))
    ok(person.put(f'/documents/{shaped}/design', json={'body': 'One protocol', 'kind': 'design'}, headers=under()))

    upkeep = opened(committed_api)['upkeep_pass']['id']
    refused(as_agent(committed_api, 'POST', f'/initiatives/{shaped}/fold', upkeep, into=into), 'upkeep_fold_of_a_shaped_initiative')
    unstamped = committed_api.call_as(AGENT).post(f'/initiatives/{shaped}/fold', json={'into': into}, headers=under(AGENT_SESSION))
    refused(unstamped, 'upkeep_fold_of_a_shaped_initiative')
    naming_another = as_agent(committed_api, 'POST', f'/initiatives/{folded}/fold', upkeep, into=into, holder='claude-code/worker')
    assert naming_another.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(naming_another)
    ok(as_agent(committed_api, 'POST', f'/initiatives/{folded}/fold', upkeep, into=into))
    person = committed_api.call_as(PERSON)
    assert sorted(issue['number'] for issue in ok(person.get('/issues', params={'initiative': into}))) == issues
    assert sorted(document['name'] for document in ok(person.get('/documents', params={'record': into}))) == ['plan', f'plan-from-{folded}']
    assert [artifact['name'] for artifact in ok(person.get('/artifacts', params={'record': into}))] == ['sketch', f'sketch-from-{folded}']
    finished(committed_api, upkeep)

    undone = ok(committed_api.call_as(PERSON).post(f'/upkeep/passes/{upkeep}/undo', headers=under()))
    assert [(field['table'], field['outcome']) for field in undone['fields']] == [('initiative_folds', 'written_back')]
    assert sorted(issue['number'] for issue in ok(person.get('/issues', params={'initiative': folded}))) == issues
    assert ok(person.get(f'/documents/{folded}/plan'))['version']['body'] == '1. Resume'
    assert person.get(f'/artifacts/{folded}/sketch/versions/1/content').content == b'resume sketch'
    assert [artifact['name'] for artifact in ok(person.get('/artifacts', params={'record': into}))] == ['sketch']
    ok(person.post(f'/initiatives/{shaped}/fold', json={'into': into}, headers=under()))


def test_a_run_with_unscored_opens_a_pass_when_no_change_waits(committed_api):
    """A judgment under the pass settles no finding and is undone with it. The placement it caused stays until the next finish."""
    person = committed_api.call_as(PERSON)
    retry = file(person, 'Retry the upload when the network drops', repo='sync')
    again = file(person, 'Retry the upload when the network drops out', repo='sync')
    urgent = file(person, 'Stop the sync deleting local edits', repo='sync')
    assert ok(person.get('/upkeep/pending'))['unscored'] == 3

    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    assert [(slot['number'], slot['listed_because'], slot['judged']) for slot in brief['unscored']] == [
        (retry, 'changed', False),
        (again, 'changed', False),
        (urgent, 'changed', False),
    ]
    assert brief['cost_unit'] == 'units'
    ok(
        as_agent(
            committed_api,
            'PUT',
            f'/records/{retry}/benefit',
            upkeep,
            benefit_per_week=2.0,
            benefit_reason='Uploads finish on a flaky network',
        )
    )
    summary = finished(committed_api, upkeep)
    assert [finding['numbers'] for finding in summary['owed'] if finding['kind'] == 'duplicate'] == [[retry, again]]
    assert [slot['number'] for slot in summary['placed']] == [retry]
    [judged] = [line['text'] for line in summary['lines'] if line['label'] == 'judged']
    assert str(retry) in judged and 'Uploads finish on a flaky network' in judged

    waiting = ok(committed_api.call_as(PERSON).get('/upkeep/pending'))
    assert (waiting['changes'], waiting['filings'], waiting['unscored'], waiting['rescorings']) == (0, 0, 2, 0)
    backfill = ok(committed_api.call_as(AGENT).post('/upkeep/passes', json={'unscored': 1}, headers=under(AGENT_SESSION)))['brief']
    assert backfill['changes'] == []
    assert [(slot['number'], slot['listed_because']) for slot in backfill['unscored']] == [(again, 'asked')]

    undone = ok(committed_api.call_as(PERSON).post(f'/upkeep/passes/{upkeep}/undo', headers=under()))
    assert sorted((field['field'], field['outcome']) for field in undone['fields']) == [
        ('benefit_per_week', 'written_back'),
        ('benefit_reason', 'written_back'),
        ('benefit_unit', 'written_back'),
    ]
    score = ok(committed_api.client.get(f'/records/{retry}'))['score']
    assert (score['band'], score['placed_score'] is not None) == ('unscored', True)


def test_an_unscored_slot_a_claim_held_against_a_pass_is_listed_once_when_the_claim_ends(committed_api):
    person = committed_api.call_as(PERSON)
    filed = file(person, 'Cache the parsed schema', repo='api')
    ok(person.post('/claims', json={'record': filed, 'holder': 'claude-code/worker', 'session': 'worker'}, headers=under('worker')))
    brief = opened(committed_api)
    upkeep = brief['upkeep_pass']['id']
    assert [(slot['number'], slot['listed_because']) for slot in brief['unscored']] == [(filed, 'changed')]
    judging = as_agent(committed_api, 'PUT', f'/records/{filed}/benefit', upkeep, benefit_per_week=2.0, benefit_reason='Runs parse once')
    refused(judging, 'upkeep_held_by_claim')
    finished(committed_api, upkeep)
    assert ok(committed_api.client.get('/upkeep/pending'))['waiting'] is False

    ok(committed_api.call_as(PERSON).post(f'/claims/{filed}/release', json={'released_by': 'river'}, headers=under()))
    waiting = ok(committed_api.client.get('/upkeep/pending'))
    assert (waiting['waiting_records'], waiting['changes'], waiting['claims_ended']) == (1, 0, 1)
    brief = opened(committed_api)
    assert [(slot['number'], slot['listed_because']) for slot in brief['unscored']] == [(filed, 'claim_ended')]
    finished(committed_api, brief['upkeep_pass']['id'])
    after = ok(committed_api.client.get('/upkeep/pending'))
    assert (after['waiting'], after['claims_ended']) == (False, 0)


def test_the_order_follows_benefit_over_cost_and_moves_only_past_the_threshold(committed_api):
    """No estimate costs each slot 1, so benefit alone sets its rate. A finish places a slot again once its log2 score moves past 1."""
    person = committed_api.call_as(PERSON)
    slow = file(person, 'Compress the nightly backup', repo='sync')
    fast = file(person, 'Resume a dropped upload', repo='sync')
    unjudged = file(person, 'Rename the sync log', repo='sync')

    def judge(number: int, benefit: float) -> None:
        ok(person.put(f'/records/{number}/benefit', json={'benefit_per_week': benefit, 'benefit_reason': 'Syncs finish sooner'}))

    def placed() -> list[dict]:
        finished(committed_api, opened(committed_api)['upkeep_pass']['id'])
        return [row for row in ok(person.get('/queue'))['queue'] if row['number'] in (slow, fast, unjudged)]

    judge(slow, 4.0)
    judge(fast, 6.0)
    assert [row['number'] for row in placed()] == [fast, slow, unjudged]

    judge(slow, 7.0)
    order = placed()
    assert [row['number'] for row in order] == [fast, slow, unjudged]
    assert [round(row['score'], 3) for row in order[:2]] == [2.585, 2.0]
    live = ok(person.get(f'/records/{slow}'))['score']
    assert (round(live['placed_score'], 3), round(live['effective_score'], 3)) == (2.0, 2.807)

    judge(slow, 16.0)
    order = placed()
    assert [(row['number'], row['band']) for row in order] == [(slow, 'week'), (fast, 'week'), (unjudged, 'unscored')]
    assert order[2]['score'] is None


def test_an_issue_judged_above_its_initiative_takes_its_own_slot_until_judged_below_it(committed_api):
    """No estimate costs each slot 1, so each score is log2 of its benefit."""
    person = committed_api.call_as(PERSON)
    plan = ok(person.post('/initiatives', json={'name': 'Resumable sync', 'summary': 'A sync resumes.'}))['initiative']['number']
    crash = file(person, 'Resume a sync after a crash', repo='sync', initiative=plan)
    reboot = file(person, 'Resume a sync after a reboot', repo='sync', initiative=plan)
    progress = file(person, 'Show sync progress', repo='sync')

    def judge(number: int, benefit: float) -> None:
        ok(person.put(f'/records/{number}/benefit', json={'benefit_per_week': benefit, 'benefit_reason': 'Syncs finish sooner'}))

    def placed() -> list[tuple]:
        finished(committed_api, opened(committed_api)['upkeep_pass']['id'])
        return [
            (row['number'], round(row['score'], 3), row['placed_by'], row['score_inherited_from'])
            for row in ok(person.get('/queue'))['queue']
            if row['number'] in (plan, crash, reboot, progress)
        ]

    judge(plan, 2.0)
    judge(crash, 16.0)
    judge(progress, 4.0)
    assert placed() == [
        (crash, 4.0, 'own', None),
        (progress, 2.0, 'own', None),
        (plan, 1.0, 'own', None),
        (reboot, 1.0, 'initiative', plan),
    ]

    judge(crash, 1.0)
    assert placed() == [
        (progress, 2.0, 'own', None),
        (plan, 1.0, 'own', None),
        (crash, 1.0, 'initiative', plan),
        (reboot, 1.0, 'initiative', plan),
    ]
