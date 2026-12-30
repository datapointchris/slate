"""The check that lets a claimed-record scope write only on a record whose live claim the write's session holds.

This is attribute-based access control: a write passes only where an attribute of the caller
matches one on the resource. Here the session that the write records is matched against the
session of the record's live claim. A person, and a client holding the route's unclaimed scope,
pass unchecked. A caller that names another session's id on purpose still passes, because slate
knows no run to tie a token to.
"""

import datetime as dt

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate.api.client_scopes import reaches_only_through_a_claimed_scope
from slate.api.exceptions import Refusal
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient
from slate.models.claim import Claim

CLAIMED_RECORD_REQUIRED_CODE = 'claimed_record_required'


def require_claimed_record(
    session: Session,
    caller: OIDCIdentity | ScopedClient,
    route: tuple[str, str],
    record: int,
    write_session: str | None,
    now: dt.datetime,
) -> None:
    """Refuse with a coded 403 a write that reaches `route` through a claimed-record scope alone, unless its session holds the record.

    `write_session` is the session that the write records, as `session_worklog` records it, so
    a write naming none is refused. A claim that waits still holds its record inside its lease.
    """
    method, template = route
    if not reaches_only_through_a_claimed_scope(caller, method, template):
        return
    live = session.scalar(select(Claim).where(Claim.record_number == record, Claim.is_live(now)))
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


def refused_because(record: int, write_session: str | None, live: Claim | None) -> str:
    """Why the write's session holds no live claim on the record, naming who holds it where anyone does."""
    if write_session is None:
        return f'{Refusal.CLAIMED_RECORD_REQUIRED} #{record}: the write names no session.'
    message = f'{Refusal.CLAIMED_RECORD_REQUIRED} #{record}: session {write_session} holds no live claim on it.'
    if live is None:
        return message
    return f'{message} {live.holder} holds its live claim in {f"session {live.session}" if live.session else "no session"}.'
