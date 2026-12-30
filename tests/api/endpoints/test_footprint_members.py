"""An issue's footprint: each repo its change reaches with its paths, declared by a write or grown by a commit link."""

from fastapi import status

from slate.api.exceptions import Refusal
from slate.api.oidc_auth import ScopedClient
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from tests.conftest import TEST_PERSON
from tests.util import show_status_and_response


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def members(issue: dict) -> list[tuple[str, list[str], str]]:
    return [(member['repo'], member['paths'], member['joined_by']) for member in issue['footprint']]


def numbers_in(client, repo: str) -> list[int]:
    return sorted(row['number'] for row in ok(client.get('/issues', params={'repo': repo})))


def test_footprint_members(txn_api_logged_in):
    client, _ = txn_api_logged_in
    old = client.post('/issues', json={'autofix': False, 'title': 'Serve the schema', 'repo': 'api'})
    assert old.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(old)
    assert '`slate update`' in old.json()['message']

    # The body `slate issues create --repo web --repo api` sends.
    footprint = [{'repo': 'web', 'paths': ['ui/schema.ts']}, {'repo': 'api', 'paths': ['src/schema.py']}]
    spread = ok(
        client.post('/issues', json={'autofix': False, 'title': 'Serve the schema to the web client', 'footprint': footprint}),
        status.HTTP_201_CREATED,
    )
    spread = spread['issue']
    assert members(spread) == [('web', ['ui/schema.ts'], 'declared'), ('api', ['src/schema.py'], 'declared')]
    spec = ok(client.get(f'/issues/{spread["number"]}', headers={'Accept': RESOURCE_MEDIA_TYPE}))['spec']
    assert members(spec) == members(spread)

    cache = ok(
        client.post(
            '/issues',
            json={'autofix': False, 'title': 'Cache the parsed schema', 'footprint': [{'repo': 'api', 'paths': ['src/cache.py']}]},
        ),
        status.HTTP_201_CREATED,
    )['issue']
    assert (numbers_in(client, 'web'), numbers_in(client, 'api')) == ([spread['number']], sorted([spread['number'], cache['number']]))

    # The body `slate issues edit N --repo api --repo docs --path api:src/z.py` sends, docs with no paths.
    edited = ok(client.patch(f'/issues/{spread["number"]}', json={'footprint': [{'repo': 'api', 'paths': ['src/z.py']}, {'repo': 'docs'}]}))
    assert members(edited['issue']) == [('api', ['src/z.py'], 'declared'), ('docs', [], 'declared')]
    assert 'footprint_member_left' in [effect['code'] for effect in edited['side_effects']]

    # A directory meets the file under it, and the same path in another repo meets nothing.
    def sharing(answer: dict) -> list[int]:
        return [warning['record'] for warning in answer['warnings'] if warning['code'] == 'open_issues_sharing_paths']

    routes = {
        'title': 'Split the routes',
        'autofix': False,
        'footprint': [{'repo': 'api', 'paths': ['src']}, {'repo': 'web', 'paths': ['src/z.py']}],
    }
    split = ok(client.post('/issues', json=routes), status.HTTP_201_CREATED)
    assert sharing(split) == sorted([spread['number'], cache['number']])
    ok(client.patch(f'/issues/{cache["number"]}', json={'status': 'completed'}))
    respread = ok(client.patch(f'/issues/{spread["number"]}', json={'footprint': [{'repo': 'api', 'paths': ['src/cache.py']}]}))
    assert sharing(respread) == [split['issue']['number']]


def test_issues_listed_by_the_paths_their_footprint_meets(txn_api_logged_in):
    client, _ = txn_api_logged_in

    def filed(title: str, footprint: list[dict]) -> int:
        return ok(client.post('/issues', json={'autofix': False, 'title': title, 'footprint': footprint}), status.HTTP_201_CREATED)[
            'issue'
        ]['number']

    directory = filed('Move the audit tables', [{'repo': 'fleet', 'paths': ['audit/findings']}])
    file = filed('Plan each row', [{'repo': 'fleet', 'paths': ['audit/findings/rows.go']}])
    filed('Name the repo alone', [{'repo': 'fleet'}])
    filed('Same path in another repo', [{'repo': 'slate', 'paths': ['audit/findings/rows.go']}])

    def listed(*paths: str, repo: str | None = 'fleet') -> list[int]:
        return sorted(row['number'] for row in ok(client.get('/issues', params={'repo': repo, 'path': list(paths)})))

    assert listed('audit/findings/rows.go') == sorted([directory, file])
    assert listed('./audit/findings/') == sorted([directory, file])
    assert listed('audit/findings/schema.sql') == [directory]
    assert listed('cmd/root.go') == []

    refused = client.get('/issues', params={'path': 'audit/findings/rows.go'})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(refused)


def test_commit_link_grows_footprint(committed_api):
    person = committed_api.call_as(TEST_PERSON)
    issue = ok(
        person.post(
            '/issues', json={'autofix': False, 'title': 'Serve the schema', 'footprint': [{'repo': 'api', 'paths': ['src/schema.py']}]}
        ),
        status.HTTP_201_CREATED,
    )
    number = issue['issue']['number']
    opened = ok(person.post('/worklogs', json={'record': number, 'opened_by': 'claude-code/builder'}), status.HTTP_201_CREATED)
    links = f'/worklogs/{opened["worklog"]["name"]}/links'

    def link(sha: str, repo: str, paths: list[str]) -> dict:
        body = {'kind': 'commit', 'ref': sha, 'repo': repo, 'paths': paths, 'linked_by': 'claude-code/builder'}
        return ok(committed_api.call_as(TEST_PERSON).post(links, json=body))

    def effects(answer: dict) -> list[tuple[str, str]]:
        return [(effect['code'], effect['message']) for effect in answer['side_effects'] + answer['warnings']]

    joined = link('a1b2c3d', 'web', ['ui/schema.ts'])
    assert [code for code, _ in effects(joined)] == ['footprint_grew']
    grown = link('b2c3d4e', 'api', ['src/routes.py', '../secrets.env'])
    assert [code for code, _ in effects(grown)] == ['footprint_grew', 'path_refused']
    assert "'../secrets.env'" in effects(grown)[1][1]
    merged = link('c3d4e5f', 'api', ['src/schema.py'])
    assert effects(merged) == []
    read = ok(person.get(f'/issues/{number}'))
    footprint = members(read)
    assert footprint == [('api', ['src/routes.py', 'src/schema.py'], 'declared'), ('web', ['ui/schema.ts'], 'a1b2c3d')]
    assert [member['is_declared'] for member in read['footprint']] == [True, False]

    stranger = committed_api.call_as(ScopedClient(client_id='slate-svc-stranger', scopes=frozenset({'slate.worklogs.write'})))
    body = {'kind': 'commit', 'ref': 'd4e5f6a', 'repo': 'docs', 'paths': ['index.md'], 'linked_by': 'slate-svc-stranger'}
    refused = stranger.post(links, json=body)
    assert refused.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(refused)
    assert Refusal.SCOPED_CLIENT_WRITES_ITS_OWN_WORKLOGS in refused.json()['message']
    assert members(ok(committed_api.call_as(TEST_PERSON).get(f'/issues/{number}'))) == footprint
