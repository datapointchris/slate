"""The routes a scoped client's token reaches, through the real app and the real dependency chain.

`get_oidc_identity` is overridden to return the caller, so these cover the gate. The token itself is
covered in `test_oidc_auth.py`.
"""

import datetime as dt
import json
from collections.abc import Iterator
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import status
from sqlalchemy import select

from slate import models
from slate.api import API_PREFIX
from slate.api.client_scopes import IDEA_UPDATE
from slate.api.client_scopes import ISSUE_CREATE
from slate.api.client_scopes import ISSUE_UPDATE
from slate.api.client_scopes import SCOPE_ROUTES
from slate.api.endpoints.ideas import SCOPED_IDEA_UPDATES
from slate.api.endpoints.issues import SCOPED_FILINGS
from slate.api.endpoints.issues import SCOPED_UPDATES
from slate.api.exceptions import Refusal
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.oidc_auth import get_oidc_identity
from slate.models.footprint_member import declared_members
from slate.services.artifacts import content_digest
from tests.util import show_status_and_response

READ = 'slate.records.read'
CLAIM = 'slate.claims.hold'
CHECKS = 'slate.checks.request'
CLOSE = 'slate.issues.close'
COMMENTS = 'slate.comments.write'
DOCUMENTS = 'slate.documents.write'
CLAIMED_COMMENTS = 'slate.claimed-record-comments.write'
CLAIMED_DOCUMENTS = 'slate.claimed-record-documents.write'
CLAIMED_ARTIFACTS = 'slate.claimed-record-artifacts.write'
FOCUS = 'slate.focus.write'
PLAN = 'slate.records.plan'
PINS = 'slate.pins.carry'
RECHECK = 'slate.records.recheck'
WORKLOGS = 'slate.worklogs.write'
SESSIONS = 'slate.sessions.write'
OBSERVE = 'slate.worklogs.observe'
IDEAS = 'slate.ideas.write'
REFS = 'slate.refs.write'
UPKEEP = 'slate.upkeep.run'
FOLD = 'slate.initiatives.fold'
WEIGHTS = 'slate.weights.write'
COST_RATES = 'slate.cost-rates.write'
JUDGE = 'slate.records.judge'
EXPORT = 'slate.changes.export'
CAPTURE_REF = 'capture/01a1b689-a5d6-7852-b675-6acbd13ece24'
RUN_POD_SESSION = 'run-pod-session'
CLOSER = 'worker/close-job@service-box'
SERVICE = 'slate-svc-worker'
PERSON = OIDCIdentity(subject='person-subject', client_id='slate-cli-laptop')
SCOPES_DOCUMENT = Path(__file__).parent / 'testdata' / 'client-scopes.json'
SCOPED_BODIES_DOCUMENT = Path(__file__).parent / 'testdata' / 'scoped-bodies.json'

# One request per read any scope lists, keyed by its template. Search names its words, and show
# names the issue by number, as the CLI sends them.
SCOPED_URLS = {
    f'{API_PREFIX}/records': '/records?search=scheduler',
    f'{API_PREFIX}/records/placed-scores': '/records/placed-scores?since=2026-11-01T00:00:00Z',
    f'{API_PREFIX}/records/batch': '/records/batch?number={issue}&number={neighbor}&number={idea}',
    f'{API_PREFIX}/records/{{number}}': '/records/{issue}',
    f'{API_PREFIX}/records/{{number}}/changes': '/records/{issue}/changes',
    f'{API_PREFIX}/records/{{number}}/checks': '/records/{issue}/checks',
    f'{API_PREFIX}/checks/due': '/checks/due?limit=5',
    f'{API_PREFIX}/claims': f'/claims?holder={SERVICE}',
    f'{API_PREFIX}/comments': '/comments?record={issue}',
    f'{API_PREFIX}/pursuits': '/pursuits',
    f'{API_PREFIX}/pursuits/{{ref:path}}': '/pursuits/{pursuit}',
    f'{API_PREFIX}/pursuits/{{ref:path}}/roadmap': '/pursuits/{pursuit}/roadmap',
    f'{API_PREFIX}/documents': '/documents?record={issue}',
    f'{API_PREFIX}/documents/{{record}}/{{name}}': '/documents/{issue}/plan',
    f'{API_PREFIX}/artifacts': '/artifacts?record={issue}',
    f'{API_PREFIX}/artifacts/{{record}}/{{name}}': '/artifacts/{issue}/sketch',
    f'{API_PREFIX}/artifacts/{{record}}/{{name}}/versions/{{version}}/content': '/artifacts/{issue}/sketch/versions/1/content',
    f'{API_PREFIX}/focus': '/focus',
    f'{API_PREFIX}/weights': '/weights',
    f'{API_PREFIX}/weights/history': '/weights/history',
    f'{API_PREFIX}/estimate-params': '/estimate-params',
    f'{API_PREFIX}/estimate-params/history': '/estimate-params/history',
    f'{API_PREFIX}/cost-rates': '/cost-rates',
    f'{API_PREFIX}/focus/history': '/focus/history',
    f'{API_PREFIX}/focus/usage': '/focus/usage',
    f'{API_PREFIX}/ideas': '/ideas',
    f'{API_PREFIX}/ideas/{{id}}': '/ideas/{idea}',
    f'{API_PREFIX}/issues': '/issues?status=all',
    f'{API_PREFIX}/queue': '/queue?step=build',
    f'{API_PREFIX}/queue/board': '/queue/board',
    f'{API_PREFIX}/vocabulary': '/vocabulary',
    f'{API_PREFIX}/issues/{{id}}': '/issues/{issue}',
    f'{API_PREFIX}/issues/{{id}}/steps': '/issues/{issue}/steps',
    f'{API_PREFIX}/labels': '/labels',
    f'{API_PREFIX}/labels/{{slug}}': '/labels/needs-design',
    f'{API_PREFIX}/initiatives': '/initiatives',
    f'{API_PREFIX}/initiatives/{{id:path}}': '/initiatives/{initiative}',
    f'{API_PREFIX}/initiatives/{{id:path}}/steps': '/initiatives/{initiative}/steps',
    f'{API_PREFIX}/initiatives/{{id:path}}/scenarios': '/initiatives/{initiative}/scenarios',
    f'{API_PREFIX}/initiatives/board': '/initiatives/board',
    f'{API_PREFIX}/initiatives/board/text': '/initiatives/board/text',
    f'{API_PREFIX}/initiatives/progress': '/initiatives/progress?initiative={initiative}',
    f'{API_PREFIX}/initiatives/shared-paths': '/initiatives/shared-paths',
    f'{API_PREFIX}/repos/board': '/repos/board',
    f'{API_PREFIX}/sessions/{{id}}': f'/sessions/{RUN_POD_SESSION}',
    f'{API_PREFIX}/tags': '/tags',
    f'{API_PREFIX}/tags/{{name}}': '/tags/security',
    f'{API_PREFIX}/totals': '/totals?record={issue}',
    f'{API_PREFIX}/forecasts': '/forecasts?by=pursuit',
    f'{API_PREFIX}/worklogs': '/worklogs?state=all',
    f'{API_PREFIX}/worklogs/current': '/worklogs/current?session=run-pod-session',
    f'{API_PREFIX}/worklogs/{{name}}': '/worklogs/{worklog}',
    f'{API_PREFIX}/changes': '/changes?limit=5',
    f'{API_PREFIX}/upkeep/pending': '/upkeep/pending',
    f'{API_PREFIX}/upkeep/passes': '/upkeep/passes',
    f'{API_PREFIX}/upkeep/passes/{{pass_id}}': '/upkeep/passes/{upkeep}',
    f'{API_PREFIX}/upkeep/passes/{{pass_id}}/brief': '/upkeep/passes/{upkeep}/brief',
}

# Each write a scope lists, as the CLI sends it: the claim holding the issue for the fix agent, the
# hold of the queue's head, the extend, wait, resume and release of the claim the fixture seeds, each
# write on the worklog the fixture seeds, the comment saying what landed, the update that completes
# the issue and names the job closing it, and each edit a planning job makes to the queue.
SCOPED_WRITES: dict[tuple[str, str, str], tuple[str, dict[str, Any] | None, int]] = {
    (CLAIM, 'POST', f'{API_PREFIX}/claims'): ('/claims', {'record': '{issue}', 'holder': SERVICE, 'minutes': 60}, status.HTTP_200_OK),
    (CLAIM, 'POST', f'{API_PREFIX}/claims/next'): ('/claims/next', {'holder': SERVICE}, status.HTTP_200_OK),
    (CLAIM, 'POST', f'{API_PREFIX}/claims/{{record}}/extend'): ('/claims/{neighbor}/extend', {'holder': SERVICE}, status.HTTP_200_OK),
    (CLAIM, 'POST', f'{API_PREFIX}/claims/{{record}}/wait'): (
        '/claims/{neighbor}/wait',
        {'holder': SERVICE, 'waiting_on': 'the review round'},
        status.HTTP_200_OK,
    ),
    (CLAIM, 'POST', f'{API_PREFIX}/claims/{{record}}/resume'): ('/claims/{neighbor}/resume', {'holder': SERVICE}, status.HTTP_200_OK),
    (CLAIM, 'POST', f'{API_PREFIX}/claims/{{record}}/advance'): (
        '/claims/{neighbor}/advance',
        {'holder': SERVICE, 'step': 'build'},
        status.HTTP_200_OK,
    ),
    (WORKLOGS, 'POST', f'{API_PREFIX}/worklogs'): ('/worklogs', {'record': '{issue}', 'opened_by': SERVICE}, status.HTTP_201_CREATED),
    (WORKLOGS, 'PATCH', f'{API_PREFIX}/worklogs/{{name}}'): ('/worklogs/{worklog}', {'step': 'build'}, status.HTTP_200_OK),
    (WORKLOGS, 'POST', f'{API_PREFIX}/worklogs/{{name}}/join'): (
        '/worklogs/{worklog}/join',
        {'session': 'run-pod-session'},
        status.HTTP_200_OK,
    ),
    (OBSERVE, 'POST', f'{API_PREFIX}/worklogs/{{name}}/join'): (
        '/worklogs/{worklog}/join',
        {'session': 'run-pod-session'},
        status.HTTP_200_OK,
    ),
    (WORKLOGS, 'POST', f'{API_PREFIX}/worklogs/{{name}}/links'): (
        '/worklogs/{worklog}/links',
        {'kind': 'pull_request', 'ref': 'https://github.com/example/repo/pull/3', 'linked_by': SERVICE},
        status.HTTP_200_OK,
    ),
    (WORKLOGS, 'POST', f'{API_PREFIX}/worklogs/{{name}}/finish'): (
        '/worklogs/{worklog}/finish',
        {'finished_by': SERVICE},
        status.HTTP_200_OK,
    ),
    (SESSIONS, 'PUT', f'{API_PREFIX}/sessions/{{id}}/amounts'): (
        f'/sessions/{RUN_POD_SESSION}/amounts',
        {'moments': [{'key': 'msg_1', 'spent_ts': '2026-11-02T12:00:00Z', 'amounts': {'cache_read': 900, 'output': 40}}]},
        status.HTTP_200_OK,
    ),
    (CLAIM, 'POST', f'{API_PREFIX}/claims/{{record}}/release'): (
        '/claims/{neighbor}/release',
        {'released_by': SERVICE},
        status.HTTP_200_OK,
    ),
    (COMMENTS, 'POST', f'{API_PREFIX}/comments'): (
        '/comments',
        {'record': '{issue}', 'body': 'Landed: a merged fix'},
        status.HTTP_201_CREATED,
    ),
    (DOCUMENTS, 'PUT', f'{API_PREFIX}/documents/{{record}}/{{name}}'): (
        '/documents/{issue}/research',
        {'body': 'What earlier work found', 'kind': 'research'},
        status.HTTP_201_CREATED,
    ),
    # Each claimed-record write sits on the neighbor, whose claim the run pod's session holds.
    (CLAIMED_COMMENTS, 'POST', f'{API_PREFIX}/comments'): (
        '/comments',
        {'record': '{neighbor}', 'body': 'Opened pull request 12', 'session': RUN_POD_SESSION},
        status.HTTP_201_CREATED,
    ),
    (CLAIMED_DOCUMENTS, 'PUT', f'{API_PREFIX}/documents/{{record}}/{{name}}'): (
        '/documents/{neighbor}/design',
        {'body': 'The design the worker stopped at', 'kind': 'design', 'session': RUN_POD_SESSION},
        status.HTTP_201_CREATED,
    ),
    (CLAIMED_ARTIFACTS, 'PUT', f'{API_PREFIX}/artifacts/{{record}}/{{name}}'): (
        f'/artifacts/{{neighbor}}/built-home-page?session={RUN_POD_SESSION}',
        {'screenshot': 'the page as built'},
        status.HTTP_201_CREATED,
    ),
    (CHECKS, 'PUT', f'{API_PREFIX}/records/{{number}}/check-request'): (
        '/records/{issue}/check-request',
        {'reason': 'its paths moved since it was filed'},
        status.HTTP_200_OK,
    ),
    (CHECKS, 'DELETE', f'{API_PREFIX}/records/{{number}}/check-request'): ('/records/{issue}/check-request', None, status.HTTP_200_OK),
    (FOCUS, 'PUT', f'{API_PREFIX}/focus'): ('/focus', {'statement': 'The scheduler first', 'until_date': '2099-12-31'}, status.HTTP_200_OK),
    (FOCUS, 'POST', f'{API_PREFIX}/focus/end'): ('/focus/end', {'reason': 'The scheduler runs'}, status.HTTP_200_OK),
    (WEIGHTS, 'PUT', f'{API_PREFIX}/weights'): (
        '/weights',
        {'file': 'cost:\n  unit: hours\n  basis: one hour of one person\n  kinds:\n    hours: 1.0\n'},
        status.HTTP_200_OK,
    ),
    (COST_RATES, 'PUT', f'{API_PREFIX}/cost-rates'): (
        '/cost-rates',
        {
            'rates': [
                {
                    'event': 'compaction',
                    'window_start_ts': '2026-11-30T00:00:00Z',
                    'window_end_ts': '2026-12-30T00:00:00Z',
                    'count': 1353,
                    'p50': {'cache_read': 1_800_000},
                    'p90': {'cache_read': 5_400_000},
                }
            ]
        },
        status.HTTP_200_OK,
    ),
    (JUDGE, 'PUT', f'{API_PREFIX}/records/{{number}}/benefit'): (
        '/records/{issue}/benefit',
        {'benefit_per_week': 2.0, 'benefit_reason': 'every scheduled run stops retrying by hand'},
        status.HTTP_200_OK,
    ),
    (JUDGE, 'PUT', f'{API_PREFIX}/ideas/{{id}}/size'): (
        '/ideas/{idea}/size',
        {'issues': 2, 'reason': 'a store and the CLI that reads it'},
        status.HTTP_200_OK,
    ),
    (CLOSE, 'PATCH', f'{API_PREFIX}/issues/{{id}}'): ('/issues/{issue}', {'status': 'completed', 'closed_by': CLOSER}, status.HTTP_200_OK),
    (RECHECK, 'PATCH', f'{API_PREFIX}/issues/{{id}}'): (
        '/issues/{issue}',
        {'description': 'It times out on a cold start'},
        status.HTTP_200_OK,
    ),
    (RECHECK, 'POST', f'{API_PREFIX}/records/{{number}}/checks'): (
        '/records/{issue}/checks',
        {'verdict': 'holds', 'evidence': 'The scheduler still drops it', 'cites': [{'kind': 'path', 'ref': 'scheduler-repo:run.py'}]},
        status.HTTP_201_CREATED,
    ),
    (PLAN, 'PATCH', f'{API_PREFIX}/issues/{{id}}'): (
        '/issues/{issue}',
        {'initiative': '{initiative}', 'acceptance': 'It answers 200', 'footprint': [{'repo': 'slate', 'paths': ['src/slate']}]},
        status.HTTP_200_OK,
    ),
    (PLAN, 'POST', f'{API_PREFIX}/issues/{{id}}/rank'): ('/issues/{step}/rank', {'after': '{next_step}'}, status.HTTP_200_OK),
    (PLAN, 'POST', f'{API_PREFIX}/issues/{{id}}/dependencies'): (
        '/issues/{issue}/dependencies',
        {'depends_on': '{neighbor}'},
        status.HTTP_201_CREATED,
    ),
    (PLAN, 'DELETE', f'{API_PREFIX}/issues/{{id}}/dependencies/{{dep_id}}'): (
        '/issues/{neighbor}/dependencies/{blocker}',
        None,
        status.HTTP_200_OK,
    ),
    (PLAN, 'POST', f'{API_PREFIX}/issues'): (
        '/issues',
        {'title': 'left of the initiative', 'initiative': '{initiative}', 'status': 'incoming'},
        status.HTTP_201_CREATED,
    ),
    (PINS, 'POST', f'{API_PREFIX}/issues'): (
        '/issues',
        {'title': 'Undo drops the last edit', 'status': 'incoming', 'autofix': False, 'pin_for': 'chris', 'pin_via': CAPTURE_REF},
        status.HTTP_201_CREATED,
    ),
    (PLAN, 'POST', f'{API_PREFIX}/initiatives'): (
        '/initiatives',
        {'name': 'grouped by a planning job', 'summary': 'A planning job grouped it.'},
        status.HTTP_201_CREATED,
    ),
    (PLAN, 'PATCH', f'{API_PREFIX}/initiatives/{{id:path}}'): (
        '/initiatives/{initiative}',
        {'status': 'dropped', 'status_reason': 'merged into another'},
        status.HTTP_200_OK,
    ),
    (PLAN, 'POST', f'{API_PREFIX}/records/{{ref:path}}/dependencies'): (
        '/records/{initiative}/dependencies',
        {'depends_on': '{issue}'},
        status.HTTP_201_CREATED,
    ),
    (PLAN, 'DELETE', f'{API_PREFIX}/records/{{ref:path}}/dependencies/{{dep_id}}'): (
        '/records/{initiative}/dependencies/{blocker}',
        None,
        status.HTTP_200_OK,
    ),
    (PLAN, 'PATCH', f'{API_PREFIX}/ideas/{{id}}'): ('/ideas/{idea}', {'pursuits': ['{pursuit_number}']}, status.HTTP_200_OK),
    (IDEAS, 'POST', f'{API_PREFIX}/ideas'): ('/ideas', {'title': 'kept from a capture', 'refs': [CAPTURE_REF]}, status.HTTP_201_CREATED),
    (REFS, 'POST', f'{API_PREFIX}/issues/{{id}}/refs'): (
        '/issues/{issue}/refs',
        {'refs': [CAPTURE_REF], 'linked_by': SERVICE},
        status.HTTP_200_OK,
    ),
    (REFS, 'POST', f'{API_PREFIX}/initiatives/{{id:path}}/refs'): (
        '/initiatives/{initiative}/refs',
        {'refs': [CAPTURE_REF]},
        status.HTTP_200_OK,
    ),
    (REFS, 'POST', f'{API_PREFIX}/ideas/{{id}}/refs'): (
        '/ideas/{idea}/refs',
        {'refs': [CAPTURE_REF], 'linked_by': SERVICE},
        status.HTTP_200_OK,
    ),
    # The fixture's pass is open under a live lease, so a second open reaches the route and answers 409.
    (UPKEEP, 'POST', f'{API_PREFIX}/upkeep/passes'): ('/upkeep/passes', None, status.HTTP_409_CONFLICT),
    (UPKEEP, 'POST', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/renew'): ('/upkeep/passes/{upkeep}/renew', None, status.HTTP_200_OK),
    (UPKEEP, 'POST', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/leave'): (
        '/upkeep/passes/{upkeep}/leave',
        {'findings': ['{finding}'], 'note': 'the two issues fix different bugs'},
        status.HTTP_200_OK,
    ),
    (UPKEEP, 'POST', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/finish'): ('/upkeep/passes/{upkeep}/finish', None, status.HTTP_200_OK),
    (FOLD, 'POST', f'{API_PREFIX}/initiatives/{{id:path}}/fold'): (
        '/initiatives/{initiative}/fold',
        {'into': '{successor}'},
        status.HTTP_200_OK,
    ),
    # The test's API exports no record, so the route answers 409 once the scope lets the request in.
    (EXPORT, 'POST', f'{API_PREFIX}/changes/export'): ('/changes/export', {'ids': ['1.1/records/{issue}']}, status.HTTP_409_CONFLICT),
}


def scoped_routes() -> Iterator[tuple[str, str, str]]:
    for scope, routes in SCOPE_ROUTES.items():
        for method, template in routes:
            yield scope, method, template


SCOPED_ROUTES = sorted(scoped_routes())


def scoped(scope: str) -> ScopedClient:
    return ScopedClient(client_id=SERVICE, scopes=frozenset({scope}))


@pytest.fixture
def as_caller(txn_api):
    """Seed the rows each scoped route reads.

    They are two free issues, an initiative, an idea, a tag, a label, a pursuit, the service's claim on the
    neighbor, its worklog, a session, a plan, a focus in force, and two steps inside an initiative
    of their own, which an issue move reorders. `caller(identity)` sets who the token says is
    calling and returns the client, and `url(template)` fills a template with the seeded rows. The
    initiative is named, as the CLI names one.
    """
    client, session = txn_api
    issue = models.Issue(title='scheduler issue', footprint=declared_members('scheduler-repo'), rank=1.0)
    neighbor = models.Issue(title='scheduler neighbor', rank=2.0)
    blocker = models.Issue(title='what the neighbor waits on', rank=3.0)
    initiative = models.Initiative(name='scheduler-initiative', summary='The scheduler can reach it.')
    idea = models.Idea(title='scheduler idea')
    tag = models.Tag(name='security', description='What an attacker reaches')
    label = models.IssueLabel(slug='needs-design', description='Waiting on a design call')
    pursuit = models.Pursuit(name='Scheduler on k3s', summary='The scheduler runs from a released image.')
    pod = models.AgentSession(id=RUN_POD_SESSION, host='run-pod')
    session.add_all([issue, neighbor, blocker, initiative, idea, tag, label, pursuit, pod])
    session.flush()
    session.add(models.IssueDependency(issue_id=neighbor.id, depends_on_id=blocker.id))
    session.add(models.InitiativeDependency(initiative_id=initiative.id, depends_on_number=blocker.number))
    now = dt.datetime.now(dt.UTC)
    session.add(
        models.Claim(
            record_number=neighbor.number, holder=SERVICE, session=RUN_POD_SESSION, started_ts=now, expires_ts=now + dt.timedelta(hours=1)
        )
    )
    session.add(models.Worklog(record_number=issue.number, sequence=1, opened_by=SERVICE, started_ts=now))
    plan = models.Document(record_number=issue.number, name='plan', kind='plan')
    session.add(models.DocumentVersion(document=plan, version=1, body='1. Fix it', written_by=PERSON.subject))
    sketch = models.Artifact(record_number=issue.number, name='sketch')
    session.add(sketch)
    session.flush()
    session.add(
        models.ArtifactVersion(
            artifact_id=sketch.id,
            version=1,
            content_type='image/png',
            byte_count=3,
            content_digest=content_digest(b'PNG'),
            written_by=PERSON.subject,
        )
    )
    session.flush()
    session.add(models.ArtifactContent(artifact_id=sketch.id, version=1, content=b'PNG'))
    session.add(models.Focus(statement='The scheduler first', until_date=dt.date(2099, 12, 31), set_by=PERSON.subject))
    successor = models.Initiative(name='scheduler-successor', summary='The scheduler runs on its own.')
    ordered = models.Initiative(name='scheduler-steps', summary='Its issues run in the order their ranks set.')
    step = models.Issue(title='scheduler step 1', initiative=ordered, rank=4.0)
    next_step = models.Issue(title='scheduler step 2', initiative=ordered, rank=5.0)
    epoch = session.scalars(select(models.FeedEpoch).order_by(models.FeedEpoch.id.desc()).limit(1)).one()
    upkeep = models.UpkeepPass(
        opened_by=SERVICE,
        lease_until_ts=now + dt.timedelta(minutes=90),
        epoch_id=epoch.id,
        from_xact_id=0,
        from_row_id=epoch.after_row_id,
        to_xact_id=0,
        to_row_id=epoch.after_row_id,
    )
    session.add_all([successor, upkeep, ordered, step, next_step])
    session.flush()
    finding = models.UpkeepFinding(
        key='duplicate:scheduler',
        kind='duplicate',
        numbers=[issue.number, neighbor.number],
        summary='two scheduler issues',
        found_pass_id=upkeep.id,
        briefed_pass_id=upkeep.id,
    )
    session.add(finding)
    session.flush()

    def caller(identity):
        client.app.dependency_overrides[get_oidc_identity] = lambda: identity
        return client

    def url(template):
        return template.format(
            issue=issue.number,
            neighbor=neighbor.number,
            blocker=blocker.number,
            initiative=initiative.name,
            idea=idea.number,
            pursuit=pursuit.name,
            pursuit_number=pursuit.number,
            worklog=f'{issue.number}.1',
            successor=successor.name,
            step=step.number,
            next_step=next_step.number,
            upkeep=upkeep.id,
            finding=finding.id,
        )

    return SimpleNamespace(caller=caller, url=url, issue=issue, initiative=initiative, session=session)


def filled(as_caller: SimpleNamespace, value: Any) -> Any:
    if isinstance(value, list):
        return [filled(as_caller, item) for item in value]
    return as_caller.url(value) if isinstance(value, str) else value


@pytest.mark.parametrize(('scope', 'method', 'template'), SCOPED_ROUTES)
def test_a_scoped_client_reaches_every_route_its_scope_lists(as_caller, scope, method, template):
    if method == 'GET':
        url, body, expected = SCOPED_URLS[template], None, status.HTTP_200_OK
    else:
        url, body, expected = SCOPED_WRITES[(scope, method, template)]
        body = body and {key: filled(as_caller, value) for key, value in body.items()}
    response = as_caller.caller(scoped(scope)).request(method, as_caller.url(url), json=body)
    assert response.status_code == expected, show_status_and_response(response)


@pytest.mark.parametrize(
    ('scope', 'method', 'url'),
    [
        (READ, 'POST', '/issues'),
        (READ, 'PATCH', '/issues/{issue}'),
        (READ, 'DELETE', '/issues/{issue}'),
        (READ, 'POST', '/claims'),
        (READ, 'POST', '/comments'),
        (READ, 'PUT', '/documents/{issue}/plan'),
        (READ, 'PUT', '/focus'),
        (READ, 'POST', '/focus/end'),
        (READ, 'POST', '/labels'),
        (READ, 'POST', '/initiatives'),
        (READ, 'PATCH', '/initiatives/{initiative}'),
        (READ, 'DELETE', '/initiatives/{initiative}'),
        (READ, 'POST', '/ideas'),
        (READ, 'POST', '/ideas/{idea}/promote'),
        (CLOSE, 'GET', '/issues/{issue}'),
        (CLOSE, 'POST', '/issues'),
        (CLOSE, 'DELETE', '/issues/{issue}'),
        (CLOSE, 'POST', '/claims'),
        (CLOSE, 'PATCH', '/initiatives/{initiative}'),
        (CLOSE, 'POST', '/comments'),
        (COMMENTS, 'DELETE', '/comments/1'),
        (COMMENTS, 'PUT', '/documents/{issue}/plan'),
        (CLAIMED_COMMENTS, 'PUT', '/documents/{neighbor}/plan'),
        (CLAIMED_DOCUMENTS, 'POST', '/comments'),
        (CLAIMED_ARTIFACTS, 'PUT', '/documents/{neighbor}/plan'),
        (FOCUS, 'GET', '/focus'),
        (FOCUS, 'PUT', '/documents/{issue}/plan'),
        (CLAIM, 'GET', '/claims'),
        (CLAIM, 'PATCH', '/issues/{issue}'),
        (CLAIM, 'POST', '/worklogs/{worklog}/links'),
        (PLAN, 'DELETE', '/issues/{issue}'),
        (PLAN, 'DELETE', '/initiatives/{initiative}'),
        (READ, 'POST', '/worklogs'),
        (WORKLOGS, 'POST', '/claims'),
        (WORKLOGS, 'GET', '/worklogs/{worklog}'),
        (OBSERVE, 'POST', '/worklogs'),
        (OBSERVE, 'POST', '/worklogs/{worklog}/finish'),
        (OBSERVE, 'POST', '/worklogs/{worklog}/links'),
        (OBSERVE, 'PATCH', '/worklogs/{worklog}'),
        (IDEAS, 'POST', '/ideas/{idea}/promote'),
        (IDEAS, 'POST', '/ideas/{idea}/refs'),
        (IDEAS, 'DELETE', '/ideas/{idea}'),
        (REFS, 'POST', '/issues'),
        (REFS, 'POST', '/ideas'),
        (READ, 'POST', '/changes/export'),
    ],
    ids=[
        'read-create',
        'read-update',
        'read-delete',
        'read-hold',
        'read-comment',
        'read-document-write',
        'read-focus-set',
        'read-focus-end',
        'read-labels-create',
        'read-initiatives-create',
        'read-initiatives-update',
        'read-initiatives-delete',
        'read-ideas-create',
        'read-ideas-promote',
        'close-read',
        'close-create',
        'close-delete',
        'close-hold',
        'close-initiative-update',
        'close-comment',
        'comments-delete',
        'comments-document-write',
        'claimed-comments-document-write',
        'claimed-documents-comment',
        'claimed-artifacts-document-write',
        'focus-read',
        'focus-document-write',
        'hold-list',
        'hold-update',
        'hold-link',
        'plan-delete',
        'plan-initiative-delete',
        'read-worklog-start',
        'worklogs-hold',
        'worklogs-read',
        'observe-start',
        'observe-finish',
        'observe-link',
        'observe-edit',
        'ideas-promote',
        'ideas-link',
        'ideas-delete',
        'refs-issue-create',
        'refs-idea-create',
        'read-changes-export',
    ],
)
def test_a_scoped_client_is_refused_off_its_scopes(as_caller, scope, method, url):
    response = as_caller.caller(scoped(scope)).request(method, as_caller.url(url), json={'title': 'written by a scoped client'})
    assert response.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(response)
    message = response.json()['message']
    assert Refusal.OUTSIDE_CLIENT_SCOPES in message
    assert all(f'{method} {template}' in message for method, template in SCOPE_ROUTES[scope])


@pytest.mark.parametrize(
    ('scopes', 'body', 'refused'),
    [
        ({CLOSE}, {'status': 'completed', 'title': 'renamed'}, 'title'),
        ({CLOSE}, {'acceptance': 'It answers 200'}, 'acceptance'),
        ({CLOSE}, {'status': 'incoming'}, 'status'),
        ({PLAN, CLOSE, RECHECK}, {'acceptance': 'It answers 200', 'description': 'rewritten'}, None),
        ({PLAN, CLOSE}, {'status': 'completed', 'acceptance': 'It answers 200'}, None),
    ],
    ids=[
        'close-an-edit-beside-a-close',
        'close-an-edit-alone',
        'close-a-status-that-keeps-it-open',
        'every-write-scope-a-plan-field-beside-a-description',
        'both-an-edit-beside-a-close',
    ],
)
def test_a_scoped_update_passes_only_whole_under_one_held_scope(as_caller, scopes, body, refused):
    client = as_caller.caller(ScopedClient(client_id=SERVICE, scopes=frozenset(scopes)))
    response = client.patch(as_caller.url('/issues/{issue}'), json=body)
    assert response.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(response)
    if refused is not None:
        assert refused in response.json()['message']


@pytest.mark.parametrize(
    'body',
    [{'title': 'ready on its own'}, {'title': 'holds its parent back', 'status': 'incoming', 'parent': '{issue}'}],
    ids=['an-open-filing', 'a-filing-under-a-parent'],
)
def test_a_scoped_filing_is_incoming_under_no_parent(as_caller, body):
    body = {key: as_caller.url(value) for key, value in body.items()}
    response = as_caller.caller(scoped(PLAN)).post(as_caller.url('/issues'), json=body)
    assert response.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(response)
    assert Refusal.SCOPED_CLIENT_FILES_ONLY_AS_INCOMING in response.json()['message']


def test_only_the_pin_scope_files_a_carried_pin_and_a_planner_or_a_person_carries_none(as_caller):
    """A capture marked now files pinned for its person under slate.pins.carry, and heads the queue once accepted.

    A planner holding slate.records.plan, the automated order, sends the same pin and is refused.
    """
    marked_now = {'title': 'Undo drops the last edit', 'status': 'incoming', 'autofix': False, 'pin_for': 'chris', 'pin_via': CAPTURE_REF}
    by_the_planner = as_caller.caller(scoped(PLAN)).post(as_caller.url('/issues'), json=marked_now)
    assert by_the_planner.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(by_the_planner)
    assert Refusal.SCOPED_CLIENT_FILES_ONLY_AS_INCOMING in by_the_planner.json()['message']
    unpinned = as_caller.caller(scoped(PINS)).post(
        as_caller.url('/issues'), json={'title': 'Undo drops the last edit', 'status': 'incoming'}
    )
    assert unpinned.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(unpinned)
    assert Refusal.SCOPED_CLIENT_FILES_ONLY_A_CARRIED_PIN in unpinned.json()['message']

    filed = as_caller.caller(scoped(PINS)).post(as_caller.url('/issues'), json=marked_now)
    assert filed.status_code == status.HTTP_201_CREATED, show_status_and_response(filed)
    number = filed.json()['issue']['number']
    accepted = as_caller.caller(scoped(RECHECK)).patch(as_caller.url(f'/issues/{number}'), json={'status': 'open'})
    assert accepted.status_code == status.HTTP_200_OK, show_status_and_response(accepted)
    head = as_caller.caller(scoped(READ)).get(as_caller.url('/queue?step=build')).json()['queue'][0]
    assert (head['number'], head['pinned'], head['record']['pinned_by'], head['record']['pinned_via']) == (
        number,
        True,
        'chris',
        CAPTURE_REF,
    )

    half = as_caller.caller(scoped(PINS)).post(as_caller.url('/issues'), json={**marked_now, 'pin_via': None})
    assert half.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(half)
    by_a_person = as_caller.caller(PERSON).post(as_caller.url('/issues'), json=marked_now)
    assert by_a_person.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(by_a_person)
    assert Refusal.PERSON_PINS_THROUGH_THE_PIN_ROUTE in by_a_person.json()['message']


def test_the_close_scope_signs_with_its_client_id_and_closes_an_issue_once(as_caller):
    client = as_caller.caller(scoped(CLOSE))
    url = as_caller.url('/issues/{issue}')
    closed = client.patch(url, json={'status': 'completed'})
    assert closed.status_code == status.HTTP_200_OK, show_status_and_response(closed)
    assert closed.json()['issue']['closed_by'] == SERVICE

    moved = client.patch(url, json={'status': 'canceled'})
    assert moved.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(moved)
    assert 'completed' in moved.json()['message']


def test_the_recheck_scope_accepts_closes_and_rewords_what_the_plan_scope_is_refused(as_caller):
    """A recheck places an incoming filing, closes what is done or duplicated, corrects a title and description, and checks each."""

    def filed(title, **fields):
        response = as_caller.caller(PERSON).post('/issues', json={'autofix': False, 'title': title, **fields})
        assert response.status_code == status.HTTP_201_CREATED, show_status_and_response(response)
        return response.json()['issue']['number']

    def shown(issue):
        return issue['title'], issue['status'], issue['description'], issue['closed_by'], (issue['duplicate_of'] or {}).get('number')

    duplicated = as_caller.issue.number
    renamed, rewritten = 'the exporter gives up after one retry', 'It gives up after one retry'
    changes = [
        (filed('filed by a hook', status='incoming'), {'status': 'open'}, 'holds', ('filed by a hook', 'open', None, None, None)),
        (
            filed('shipped last week'),
            {'status': 'completed', 'closed_by': CLOSER},
            'done',
            ('shipped last week', 'completed', None, CLOSER, None),
        ),
        (
            filed('the scheduler issue again'),
            {'status': 'canceled', 'duplicate_of': duplicated},
            'duplicate',
            ('the scheduler issue again', 'canceled', None, SERVICE, duplicated),
        ),
        (
            filed('the exporter times out', description='It times out'),
            {'title': renamed, 'description': rewritten},
            'corrected',
            (renamed, 'open', rewritten, None, None),
        ),
    ]
    planner = as_caller.caller(scoped(PLAN))
    for number, body, _, _ in changes:
        refused = planner.patch(f'/issues/{number}', json=body)
        assert refused.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(refused)

    rechecker = as_caller.caller(scoped(RECHECK))
    for number, body, verdict, reached in changes:
        written = rechecker.patch(f'/issues/{number}', json=body)
        assert written.status_code == status.HTTP_200_OK, show_status_and_response(written)
        assert shown(written.json()['issue']) == reached
        checked = rechecker.post(f'/records/{number}/checks', json={'verdict': verdict, 'evidence': 'Read against the scheduler'})
        assert checked.status_code == status.HTTP_201_CREATED, show_status_and_response(checked)
        assert checked.json()['check']['checked_by'] == SERVICE

    accepted = changes[0][0]
    again = rechecker.patch(f'/issues/{accepted}', json={'status': 'open'})
    assert again.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(again)
    assert f'#{accepted} is open' in again.json()['message']


def test_the_hold_scope_releases_another_holders_claim_only_bare_while_it_waits_on_a_window(as_caller):
    """A person may release whoever holds a record, so without the narrowing a job could free a session's work.

    A holder parking its claim on a window hands the release to the queue, which sends it as fleet's daemon does.
    """
    record = str(as_caller.initiative.number)
    release, park = f'/claims/{record}/release', f'/claims/{record}/wait'
    peer = 'claude-code/peer'
    held = as_caller.caller(PERSON).post('/claims', json={'record': record, 'holder': peer})
    assert held.status_code == status.HTTP_200_OK, show_status_and_response(held)
    worklog = held.json()['claim']['worklog']

    for kind in (None, 'person', 'window'):
        if kind is not None:
            parked = as_caller.caller(PERSON).post(park, json={'holder': peer, 'waiting_on': f'a {kind}', 'kind': kind})
            assert parked.status_code == status.HTTP_200_OK, show_status_and_response(parked)
        service = as_caller.caller(scoped(CLAIM))
        refused = service.post(release, json={'released_by': SERVICE, 'step_finished': kind == 'window'})
        assert refused.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(refused)
        refusal = Refusal.SCOPED_CLIENT_RELEASES_A_WINDOW_WAIT_BARE if kind == 'window' else Refusal.SCOPED_CLIENT_RELEASES_ITS_OWN
        assert refusal in refused.json()['message']
        assert f'claimed by {peer}' in refused.json()['message']

    released = service.post(release, json={'released_by': SERVICE})
    assert released.status_code == status.HTTP_200_OK, show_status_and_response(released)
    claim = released.json()['claim']
    assert (claim['holder'], claim['ending'], claim['ended_by']) == (peer, 'released', SERVICE)
    assert [warning['code'] for warning in released.json()['warnings']] == ['released_anothers_claim']
    ended = as_caller.caller(PERSON).get(f'/worklogs/{worklog}').json()
    assert (ended['outcome'], ended['ended_by']) == ('released', SERVICE)


def test_the_hold_scope_holds_and_releases_under_its_own_id(as_caller):
    record = as_caller.url('{issue}')
    release = as_caller.url('/claims/{issue}/release')
    service = as_caller.caller(scoped(CLAIM))
    signed = service.post('/claims', json={'record': record, 'holder': 'claude-code/peer'})
    assert signed.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(signed)
    assert Refusal.SCOPED_CLIENT_CLAIMS_AS_ITSELF in signed.json()['message']

    held = service.post('/claims', json={'record': record, 'holder': SERVICE})
    assert held.status_code == status.HTTP_200_OK, show_status_and_response(held)
    assert held.json()['claim']['holder'] == SERVICE
    released = service.post(release, json={'released_by': SERVICE})
    assert released.status_code == status.HTTP_200_OK, show_status_and_response(released)
    assert released.json()['claim']['ending'] == 'released'


@pytest.mark.parametrize(
    ('method', 'path', 'body'),
    [
        ('POST', '/finish', {'finished_by': SERVICE}),
        ('POST', '/join', {'session': 'peer-session'}),
        ('PATCH', '', {'step': 'build'}),
    ],
    ids=['finish', 'join', 'edit'],
)
def test_the_worklogs_scope_joins_edits_and_finishes_only_a_worklog_its_client_opened(as_caller, method, path, body):
    """A job joining a session into another's worklog stamps that session's commits onto it, and finishing one ends its spans."""
    opened = as_caller.caller(PERSON).post('/worklogs', json={'record': as_caller.url('{issue}'), 'opened_by': 'claude-code/peer'})
    assert opened.status_code == status.HTTP_201_CREATED, show_status_and_response(opened)

    url = f'/worklogs/{opened.json()["worklog"]["name"]}{path}'
    refused = as_caller.caller(scoped(WORKLOGS)).request(method, url, json=body)
    assert refused.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(refused)
    assert Refusal.SCOPED_CLIENT_WRITES_ITS_OWN_WORKLOGS in refused.json()['message']
    assert 'claude-code/peer' in refused.json()['message']


def test_the_observe_scope_joins_a_session_to_a_worklog_another_client_opened(as_caller):
    """A reviewer's pod holds no worklog of its own, so its tokens reach the record only by joining the one its round names."""
    opened = as_caller.caller(PERSON).post('/worklogs', json={'record': as_caller.url('{issue}'), 'opened_by': 'claude-code/peer'})
    assert opened.status_code == status.HTTP_201_CREATED, show_status_and_response(opened)

    name = opened.json()['worklog']['name']
    joined = as_caller.caller(scoped(OBSERVE)).post(f'/worklogs/{name}/join', json={'session': RUN_POD_SESSION})
    assert joined.status_code == status.HTTP_200_OK, show_status_and_response(joined)
    assert RUN_POD_SESSION in [span['session'] for span in joined.json()['worklog']['spans']]


def test_a_scope_the_table_does_not_name_reaches_nothing(as_caller):
    client = as_caller.caller(ScopedClient(client_id=SERVICE, scopes=frozenset({'slate.unknown'})))
    response = client.get('/issues')
    assert response.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(response)


def test_a_person_reaches_a_route_no_scope_lists(as_caller):
    response = as_caller.caller(PERSON).post('/labels', json={'slug': 'written-by-a-person'})
    assert response.status_code == status.HTTP_201_CREATED, show_status_and_response(response)


def test_the_audit_trail_names_who_made_each_edit(as_caller):
    edited = as_caller.caller(PERSON).patch(as_caller.url('/issues/{issue}'), json={'title': 'retitled'})
    assert edited.status_code == status.HTTP_200_OK, show_status_and_response(edited)

    service = as_caller.caller(ScopedClient(client_id=SERVICE, scopes=frozenset({PLAN, CLAIM})))
    planned = service.patch(as_caller.url('/issues/{issue}'), json={'acceptance': 'It answers 200'})
    assert planned.status_code == status.HTTP_200_OK, show_status_and_response(planned)
    claimed = service.post('/claims', json={'record': as_caller.url('{issue}'), 'holder': SERVICE, 'minutes': 60})
    assert claimed.status_code == status.HTTP_200_OK, show_status_and_response(claimed)

    trail = as_caller.session.scalars(
        select(models.RecordChange)
        .where(models.RecordChange.table_name == 'issues', models.RecordChange.record_id == str(as_caller.issue.id))
        .where(models.RecordChange.operation == 'update')
        .order_by(models.RecordChange.id)
    ).all()
    retitle, plan = trail
    assert (retitle.actor, retitle.changes['title']) == (PERSON.subject, {'old': 'scheduler issue', 'new': 'retitled'})
    assert (plan.actor, plan.changes['acceptance']['new']) == (SERVICE, 'It answers 200')
    held = as_caller.session.scalars(
        select(models.RecordChange).where(
            models.RecordChange.table_name == 'claims', models.RecordChange.record_id == str(claimed.json()['claim']['id'])
        )
    ).one()
    assert (held.operation, held.actor, held.changes['holder']) == ('insert', SERVICE, {'new': SERVICE})


def test_no_credentials_is_401(as_caller):
    response = as_caller.caller(None).get('/issues')
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, show_status_and_response(response)


def test_the_documents_the_cli_reads_hold_what_each_scope_reaches():
    """The CLI's suite holds the scopes each command declares, and every request it sends, against these files.

    The first is the routes each scope reaches. The second is the bodies each scope may send to a
    route whose handler narrows it, which `refuse_a_scoped_update` and `refuse_a_scoped_filing` read.
    Its fake provider grants the scope the CLI spells, so a scope renamed here would otherwise pass
    both suites and answer 403 to every scheduled run. A stale file is rewritten here and the test
    fails, so the change is committed beside the table. A scope reaching a narrowed route with no
    bodies of its own would be refused every one, so each route's tables name the same scopes.
    """
    narrowed = {ISSUE_UPDATE: SCOPED_UPDATES, ISSUE_CREATE: SCOPED_FILINGS, IDEA_UPDATE: SCOPED_IDEA_UPDATES}
    for route, narrowings in narrowed.items():
        reaching = sorted(scope for scope, routes in SCOPE_ROUTES.items() if route in routes)
        assert reaching == sorted(narrowings), f'{reaching} reach {route}, and its table narrows {sorted(narrowings)}'
    table = {scope: sorted(f'{method} {template}' for method, template in SCOPE_ROUTES[scope]) for scope in sorted(SCOPE_ROUTES)}
    bodies = {
        ' '.join(route): {
            scope: [
                {
                    'fields': sorted(body.fields),
                    **({'required': sorted(body.required)} if body.required else {}),
                    **({'statuses': sorted(body.statuses)} if body.statuses else {}),
                    **({'from': sorted(body.from_statuses)} if body.from_statuses else {}),
                }
                for body in narrowing.bodies
            ]
            for scope, narrowing in narrowings.items()
        }
        for route, narrowings in narrowed.items()
    }
    stale = []
    for path, content in ((SCOPES_DOCUMENT, table), (SCOPED_BODIES_DOCUMENT, bodies)):
        document = json.dumps(content, indent=2) + '\n'
        if not path.exists() or path.read_text() != document:
            path.parent.mkdir(exist_ok=True)
            path.write_text(document)
            stale.append(path.name)
    assert not stale, f'{", ".join(stale)} did not hold what the API narrows to each scope and has been rewritten; commit it'


def test_the_documents_scope_adds_a_version_as_its_client_id_and_only_it_reaches_the_write(as_caller):
    url = as_caller.url('/documents/{issue}/plan')
    refused = as_caller.caller(scoped(COMMENTS)).put(url, json={'body': '2. Fix it better'})
    assert refused.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(refused)

    written = as_caller.caller(scoped(DOCUMENTS)).put(url, json={'body': '2. Fix it better'})
    assert written.status_code == status.HTTP_200_OK, show_status_and_response(written)
    version = written.json()['document']['version']
    assert (version['version'], version['written_by']) == (2, SERVICE)


@pytest.mark.parametrize(
    ('method', 'template'),
    [
        *(
            (method, f'/{noun}/pin')
            for method, noun in product(('POST', 'DELETE'), ('issues/{issue}', 'initiatives/{initiative}', 'ideas/{idea}'))
        ),
        ('POST', '/claims/{neighbor}/adopt'),
    ],
)
def test_no_scope_reaches_a_pin_or_an_adopt(as_caller, method, template):
    every_scope = ScopedClient(client_id=SERVICE, scopes=frozenset(SCOPE_ROUTES))
    response = as_caller.caller(every_scope).request(method, as_caller.url(template), json={})
    assert response.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(response)
