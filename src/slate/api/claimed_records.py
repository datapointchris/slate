"""The check that lets a claimed-record scope write only on a record whose live claim the write's session holds.

This is attribute-based access control: a write passes only where an attribute of the caller
matches one on the resource. Here the session that the write records is matched against the
session of the record's live claim. A person, and a client holding the route's unclaimed scope,
pass unchecked. A caller that names another session's id on purpose still passes, because slate
knows no run to tie a token to.

Each route that a claimed-record scope reaches takes `ClaimedRecord`, and its handler calls
`require` once it knows the record and the session. `create_api` refuses to start where a route in
`CLAIMED_RECORD_ROUTES` takes no `ClaimedRecord`, so the table and the handlers cannot disagree.
"""

import datetime as dt
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated
from typing import Any
from typing import get_args
from typing import get_type_hints

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from fastapi.routing import APIRoute
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate.api import API_PREFIX
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.client_scopes import CLAIMED_RECORD_ROUTES
from slate.api.client_scopes import CLAIMED_RECORD_SCOPE_PREFIX
from slate.api.client_scopes import SCOPE_ROUTES
from slate.api.client_scopes import reaches_only_through_a_claimed_scope
from slate.api.exceptions import Refusal
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.models.claim import Claim

CLAIMED_RECORD_REQUIRED_CODE = 'claimed_record_required'


@dataclass(frozen=True)
class ClaimedRecordCheck:
    """The request's caller and route, held until the handler knows which record it writes and for which session."""

    session: Session
    caller: OIDCIdentity | ScopedClient
    method: str
    template: str | None

    def require(self, record: int, write_session: str | None, now: dt.datetime) -> None:
        """Refuse with a coded 403 a write that reaches its route through a claimed-record scope alone, unless its session holds the record.

        `write_session` is the session that the write records, as `session_worklog` records it, so
        a write naming none is refused. A claim that waits still holds its record inside its lease.
        """
        if not reaches_only_through_a_claimed_scope(self.caller, self.method, self.template):
            return
        live = self.session.scalar(select(Claim).where(Claim.record_number == record, Claim.is_live(now)))
        if write_session is not None and live is not None and live.session == write_session:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                'message': refused_because(record, write_session, live),
                'code': CLAIMED_RECORD_REQUIRED_CODE,
                'record': record,
                'session': write_session,
            },
        )


def claimed_record_check(request: Request, session: DbSession, caller: CurrentCaller) -> ClaimedRecordCheck:
    """The check for this request, on the template the scope gate reads, from the table `create_api` builds."""
    template = request.app.state.route_templates.get((request.method, request.scope.get('endpoint')))
    return ClaimedRecordCheck(session, caller, request.method, template)


ClaimedRecord = Annotated[ClaimedRecordCheck, Depends(claimed_record_check)]


def refused_because(record: int, write_session: str | None, live: Claim | None) -> str:
    """Why the write's session holds no live claim on the record, naming who holds it where anyone does."""
    if write_session is None:
        return f'{Refusal.CLAIMED_RECORD_REQUIRED} #{record}: the write names no session.'
    message = f'{Refusal.CLAIMED_RECORD_REQUIRED} #{record}: session {write_session} holds no live claim on it.'
    if live is None:
        return message
    return f'{message} {live.holder} holds its live claim in {f"session {live.session}" if live.session else "no session"}.'


def refuse_unchecked_claimed_record_routes(
    routers: Sequence[tuple[str, APIRouter]],
    scope_routes: Mapping[str, frozenset[tuple[str, str]]] = SCOPE_ROUTES,
    claimed: Mapping[str, frozenset[tuple[str, str]]] = CLAIMED_RECORD_ROUTES,
) -> None:
    """Refuse an app where a claimed-record scope would reach a write unchecked.

    Two mistakes would let one through. A scope named as claimed-record could be listed outside
    `CLAIMED_RECORD_ROUTES`, so no check knows it. A route could be listed in that table while its
    handler takes no `ClaimedRecord`.
    """
    outside = sorted(scope for scope in scope_routes if scope.startswith(CLAIMED_RECORD_SCOPE_PREFIX) and scope not in claimed)
    checked = {
        (method, f'{API_PREFIX}{prefix}{route.path}')
        for prefix, router in routers
        for route in router.routes
        if isinstance(route, APIRoute) and takes_the_check(route.endpoint)
        for method in route.methods or ()
    }
    unchecked = sorted(
        f'{method} {template}' for routes in claimed.values() for method, template in routes if (method, template) not in checked
    )
    if outside or unchecked:
        raise RuntimeError(
            f'claimed-record scopes outside CLAIMED_RECORD_ROUTES: {outside or "none"}; '
            f'claimed-record routes whose handler takes no ClaimedRecord: {unchecked or "none"}'
        )


def takes_the_check(endpoint: Callable[..., Any]) -> bool:
    """Whether the handler takes a parameter that `claimed_record_check` resolves, as `ClaimedRecord` declares one."""
    hints = get_type_hints(endpoint, include_extras=True)
    return any(getattr(each, 'dependency', None) is claimed_record_check for hint in hints.values() for each in get_args(hint)[1:])
