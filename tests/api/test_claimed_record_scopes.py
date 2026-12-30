"""Each claimed-record scope writes its noun only on a record whose live claim the write's session holds.

A person, and a client holding the route's unclaimed scope, write anywhere. A worker holding a
claimed-record scope writes where its session holds the record's live claim, including a claim it
held again after the lease lapsed. Every other worker write answers a 403 coded
`claimed_record_required`, which names the record and the session.
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from fastapi import status
from httpx2 import Response

from slate import models
from slate.api import API_PREFIX
from slate.api.claimed_records import CLAIMED_RECORD_REQUIRED_CODE
from slate.api.claimed_records import refuse_unchecked_claimed_record_routes
from slate.api.client_scopes import CLAIMED_RECORD_ARTIFACTS
from slate.api.client_scopes import CLAIMED_RECORD_COMMENTS
from slate.api.client_scopes import CLAIMED_RECORD_DOCUMENTS
from slate.api.client_scopes import CLAIMED_RECORD_ROUTES
from slate.api.client_scopes import COMMENT_ADD
from slate.api.client_scopes import ISSUE_UPDATE
from slate.api.client_scopes import SCOPE_ROUTES
from slate.api.main import RESOURCE_ROUTERS
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.oidc_auth import get_oidc_identity
from tests.util import show_status_and_response

SERVICE = 'slate-svc-fleet-runs'
HOLD = 'slate.claims.hold'
WORKER_SESSION = 'worker-session'
RESUBMITTED_SESSION = 'resubmitted-worker-session'
PERSON = OIDCIdentity(subject='person-subject', client_id='slate-cli-laptop')


def naming(session: str | None) -> dict[str, str]:
    return {} if session is None else {'session': session}


def comment(client, record: int, session: str | None) -> Response:
    return client.post('/comments', json={'record': str(record), 'body': 'Opened pull request 12', **naming(session)})


def document(client, record: int, session: str | None) -> Response:
    return client.put(f'/documents/{record}/research', json={'body': 'What earlier work found', 'kind': 'research', **naming(session)})


def artifact(client, record: int, session: str | None) -> Response:
    return client.put(f'/artifacts/{record}/home-page', params=naming(session), content=b'PNG', headers={'Content-Type': 'image/png'})


@dataclass(frozen=True)
class Write:
    claimed_scope: str
    # None where no unclaimed scope reaches the route, as for the artifact write.
    unclaimed_scope: str | None
    send: Callable[..., Response]


WRITES = {
    'comment': Write(CLAIMED_RECORD_COMMENTS, 'slate.comments.write', comment),
    'document': Write(CLAIMED_RECORD_DOCUMENTS, 'slate.documents.write', document),
    'artifact': Write(CLAIMED_RECORD_ARTIFACTS, None, artifact),
}


@pytest.fixture
def claims(txn_api):
    """Two issues, a hold through the real route as the worker's client, and a claim of the worker's whose lease ran out an hour ago."""
    client, db = txn_api
    carried = models.Issue(title='the issue the worker carries', rank=1.0)
    elsewhere = models.Issue(title='an issue another worker carries', rank=2.0)
    db.add_all([carried, elsewhere, models.AgentSession(id=WORKER_SESSION)])
    db.flush()

    def calling(identity: OIDCIdentity | ScopedClient):
        client.app.dependency_overrides[get_oidc_identity] = lambda: identity
        return client

    def hold(number: int, session: str) -> dict:
        holder = calling(ScopedClient(client_id=SERVICE, scopes=frozenset({HOLD})))
        held = holder.post('/claims', json={'record': str(number), 'holder': SERVICE, 'session': session, 'minutes': 60})
        assert held.status_code == status.HTTP_200_OK, show_status_and_response(held)
        return held.json()

    def lapsed(number: int) -> None:
        now = dt.datetime.now(dt.UTC)
        started, expired = now - dt.timedelta(hours=2), now - dt.timedelta(hours=1)
        db.add(models.Claim(record_number=number, holder=SERVICE, session=WORKER_SESSION, started_ts=started, expires_ts=expired))
        db.flush()

    return SimpleNamespace(calling=calling, hold=hold, lapsed=lapsed, record=carried.number, elsewhere=elsewhere.number)


def worker(write: Write) -> ScopedClient:
    return ScopedClient(client_id=SERVICE, scopes=frozenset({write.claimed_scope, HOLD}))


def a_person(claims, write):
    return PERSON, None


def a_client_with_the_unclaimed_scope(claims, write):
    return ScopedClient(client_id=SERVICE, scopes=frozenset({write.unclaimed_scope})), WORKER_SESSION


def a_live_claim(claims, write):
    claims.hold(claims.record, WORKER_SESSION)
    return worker(write), WORKER_SESSION


def a_lapsed_claim(claims, write):
    claims.lapsed(claims.record)
    return worker(write), WORKER_SESSION


def a_lapsed_claim_held_again(claims, write):
    claims.lapsed(claims.record)
    again = claims.hold(claims.record, WORKER_SESSION)
    assert 'expired_claim_ended' in [effect['code'] for effect in again['side_effects']]
    return worker(write), WORKER_SESSION


def naming_no_session(claims, write):
    claims.hold(claims.record, WORKER_SESSION)
    return worker(write), None


def naming_a_session_that_holds_another_record(claims, write):
    claims.hold(claims.elsewhere, WORKER_SESSION)
    return worker(write), WORKER_SESSION


def a_second_session_under_the_same_holder(claims, write):
    claims.hold(claims.record, WORKER_SESSION)
    again = claims.hold(claims.record, RESUBMITTED_SESSION)
    assert [warning['code'] for warning in again['warnings']] == ['already_held']
    return worker(write), RESUBMITTED_SESSION


# Each caller, and the sessions its refusal names, or None where it writes.
CALLERS = [
    ('a-person', a_person, None),
    ('a-client-with-the-unclaimed-scope', a_client_with_the_unclaimed_scope, None),
    ('a-live-claim', a_live_claim, None),
    ('a-lapsed-claim', a_lapsed_claim, [WORKER_SESSION]),
    ('a-lapsed-claim-held-again', a_lapsed_claim_held_again, None),
    ('naming-no-session', naming_no_session, []),
    ('naming-a-session-that-holds-another-record', naming_a_session_that_holds_another_record, [WORKER_SESSION]),
    ('a-second-session-under-the-same-holder', a_second_session_under_the_same_holder, [RESUBMITTED_SESSION, WORKER_SESSION]),
]

DECISIONS = [
    pytest.param(noun, case, named, id=f'{noun}-{name}')
    for noun, write in WRITES.items()
    for name, case, named in CALLERS
    if write.unclaimed_scope is not None or case is not a_client_with_the_unclaimed_scope
]


@pytest.mark.parametrize(('noun', 'case', 'named'), DECISIONS)
def test_a_claimed_record_scope_writes_only_where_the_writes_session_holds_the_live_claim(claims, noun, case, named):
    write = WRITES[noun]
    identity, session = case(claims, write)
    answer = write.send(claims.calling(identity), claims.record, session)
    if named is None:
        assert answer.status_code == status.HTTP_201_CREATED, show_status_and_response(answer)
        return
    assert answer.status_code == status.HTTP_403_FORBIDDEN, show_status_and_response(answer)
    refused = answer.json()
    assert (refused['code'], refused['record'], refused['session']) == (CLAIMED_RECORD_REQUIRED_CODE, claims.record, session)
    assert f'#{claims.record}' in refused['message']
    assert all(each in refused['message'] for each in named), refused['message']


def test_a_claim_waiting_on_its_review_round_still_lets_its_session_write_the_dispositions(claims):
    """A wait never moves a claim's expiry, so inside its lease the claim still holds the issue the round is over."""
    claims.hold(claims.record, WORKER_SESSION)
    client = claims.calling(ScopedClient(client_id=SERVICE, scopes=frozenset({CLAIMED_RECORD_DOCUMENTS, HOLD})))
    parked = client.post(f'/claims/{claims.record}/wait', json={'holder': SERVICE, 'waiting_on': 'review round 1', 'kind': 'review'})
    assert parked.status_code == status.HTTP_200_OK, show_status_and_response(parked)
    assert parked.json()['claim']['waiting']['kind'] == 'review'

    disposed = client.put(
        f'/documents/{claims.record}/round-1',
        json={'body': '1. Fixed in the next commit', 'kind': 'review-round', 'session': WORKER_SESSION},
    )
    assert disposed.status_code == status.HTTP_201_CREATED, show_status_and_response(disposed)
    assert disposed.json()['document']['version']['written_by'] == SERVICE


@pytest.mark.parametrize(
    ('scope_routes', 'claimed', 'named'),
    [
        (
            {**SCOPE_ROUTES, 'slate.claimed-record-issues.write': frozenset({ISSUE_UPDATE})},
            CLAIMED_RECORD_ROUTES,
            'slate.claimed-record-issues.write',
        ),
        (
            SCOPE_ROUTES,
            {**CLAIMED_RECORD_ROUTES, CLAIMED_RECORD_COMMENTS: frozenset({COMMENT_ADD, ('DELETE', f'{API_PREFIX}/comments/{{id}}')})},
            f'DELETE {API_PREFIX}/comments/{{id}}',
        ),
    ],
    ids=['a-claimed-record-scope-listed-outside-its-table', 'a-claimed-record-route-whose-handler-takes-no-check'],
)
def test_the_app_refuses_to_start_where_a_claimed_record_scope_would_reach_a_write_unchecked(scope_routes, claimed, named):
    """The next claimed-record scope, or the comment delete added to the comments one, would otherwise pass the gate unchecked."""
    refuse_unchecked_claimed_record_routes(RESOURCE_ROUTERS)
    with pytest.raises(RuntimeError, match='claimed-record') as refused:
        refuse_unchecked_claimed_record_routes(RESOURCE_ROUTERS, scope_routes, claimed)
    assert named in str(refused.value)
