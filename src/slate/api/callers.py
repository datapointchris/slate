"""Who is calling: a person's CLI or a scoped service client, each established by a verified token.

slate keeps no accounts. A person is whoever the identity provider says signed the token, and every
write they make records their `sub` as its actor. A service client is named by its client id.
"""

from typing import Annotated
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

import structlog
from fastapi import Depends
from fastapi import Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from slate.api.client_scopes import permits
from slate.api.client_scopes import reachable
from slate.api.exceptions import ForbiddenException
from slate.api.exceptions import Refusal
from slate.api.exceptions import UnauthorizedException
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.api.oidc_auth import get_oidc_identity
from slate.api.read_declarations import reads_at_one_snapshot
from slate.api.request_zone import CALENDAR_FALLBACK_ZONE
from slate.database.session import get_sqlalchemy_session
from slate.database.writer_settings import bind_actor
from slate.services.record_lookup import mark_request

# The methods that read and never write, as RFC 9110 calls them safe.
SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})
# Sent as `true`, it reads a retired number as the record that number leads to.
FOLLOW_REDIRECTS_HEADER = 'Slate-Follow-Redirects'

logger = structlog.get_logger()

# The level a tagged GET reads at, so its version and its answer each read one snapshot.
ONE_SNAPSHOT = 'REPEATABLE READ'


def request_session(request: Request, session: Annotated[Session, Depends(get_sqlalchemy_session)]) -> Session:
    """The request's session, whose every transaction a GET on a tagged route reads at REPEATABLE READ.

    The level rides on the session's engine, so no connection is checked out here. The first
    statement takes one, after the token is verified. Every other request keeps the engine's READ
    COMMITTED. A write there waits on a row another transaction changed and then goes through,
    where REPEATABLE READ would fail it with a serialization error. A session bound to a
    connection already open, as a test's shared transaction is, reads at that connection's level.
    """
    if reads_at_one_snapshot(request) and isinstance(session.bind, Engine):
        session.bind = session.bind.execution_options(isolation_level=ONE_SNAPSHOT)
    return session


def get_current_caller(
    request: Request,
    identity: Annotated[OIDCIdentity | ScopedClient | None, Depends(get_oidc_identity)],
    session: Annotated[Session, Depends(request_session)],
) -> OIDCIdentity | ScopedClient:
    """The verified caller, or 401 without a token and 403 for a scoped client outside its scopes."""
    if identity is None:
        raise UnauthorizedException(Refusal.INVALID_CREDENTIALS, logger)
    if isinstance(identity, ScopedClient):
        template = request.app.state.route_templates.get((request.method, request.scope.get('endpoint')))
        if not permits(identity.scopes, request.method, template):
            logger.warning('scoped_client_outside_scopes', client_id=identity.client_id, path=request.url.path)
            raise ForbiddenException(f'{Refusal.OUTSIDE_CLIENT_SCOPES}; {reachable(identity.scopes)}', logger)
        bind_actor(session, identity.client_id)
        logger.debug('auth_method_scoped_client', client_id=identity.client_id, path=request.url.path)
        return identity
    bind_actor(session, identity.actor)
    logger.debug('auth_method_person', subject=identity.subject, username=identity.username, client_id=identity.client_id)
    return identity


def mark_request_on_session(request: Request, session: Annotated[Session, Depends(request_session)]) -> None:
    """Say on the session how a retired number answers, before any route resolves a record.

    A write through one is refused. A read follows one only where the request sends
    `FOLLOW_REDIRECTS_HEADER: true`, as the CLI does from the release that reads where a number
    leads. The zone is the one the request names in `timezone`, so a refusal dates the redirect on
    the reader's calendar. A request naming none, or naming a zone that does not exist, is dated in
    UTC here, and the route's own validation still refuses a zone that does not exist.
    """
    zone = request.query_params.get('timezone') or CALENDAR_FALLBACK_ZONE
    try:
        ZoneInfo(zone)
    except ZoneInfoNotFoundError, ValueError:
        zone = CALENDAR_FALLBACK_ZONE
    follows = request.headers.get(FOLLOW_REDIRECTS_HEADER, '').lower() == 'true'
    mark_request(session, request.method not in SAFE_METHODS, follows, zone)


def caller_actor(caller: OIDCIdentity | ScopedClient) -> str:
    """The name a caller's writes are signed with, as `bind_actor` records it."""
    return caller.client_id if isinstance(caller, ScopedClient) else caller.actor


def refuse_acting_for_another(caller: OIDCIdentity | ScopedClient, named: str, refusal: Refusal) -> None:
    """Refuse a scoped client naming anyone but itself, since its token says which service it is and nothing says which worker acted."""
    if isinstance(caller, ScopedClient) and named != caller.client_id:
        raise ForbiddenException(f'{refusal}, {caller.client_id}, not {named}', logger)


def signer_named_or_caller(caller: OIDCIdentity | ScopedClient, named: str | None, refusal: Refusal) -> str:
    """Who a write is signed by: `named` where the request gives one, else the caller, refusing a scoped client naming another."""
    signer = named or caller_actor(caller)
    refuse_acting_for_another(caller, signer, refusal)
    return signer


DbSession = Annotated[Session, Depends(request_session)]
CurrentCaller = Annotated[OIDCIdentity | ScopedClient, Depends(get_current_caller)]
