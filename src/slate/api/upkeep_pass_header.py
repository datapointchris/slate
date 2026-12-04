"""Stamp a write with the upkeep pass its request names, after admitting the pass.

The CLI sends `Slate-Upkeep-Pass: <id>` on every request while `SLATE_UPKEEP_PASS` holds a pass id.
A write carrying it is admitted only while that pass is open under a live lease, and only from the
client that opened it, and the admission renews the lease. The trail then records the write's
`job_run_id` as `upkeep/<id>`. Admission also reads the live claims, and `services/upkeep_holds.py`
refuses the commit where a person or one of those claims holds what it wrote. A read ignores the
header. So do the `/upkeep` routes, which name their pass in the path.
"""

import datetime as dt

import structlog
from fastapi import Request

from slate.api.callers import SAFE_METHODS
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.database.writer_settings import bind_writer_stamp
from slate.services.upkeep_holds import note_claims_at_admission
from slate.services.upkeep_passes import admit

UPKEEP_PASS_HEADER = 'Slate-Upkeep-Pass'
UPKEEP_ROUTES = '/upkeep'


def stamp_upkeep_pass(request: Request, session: DbSession, caller: CurrentCaller) -> None:
    header = request.headers.get(UPKEEP_PASS_HEADER)
    if not header or request.method in SAFE_METHODS:
        return
    template = request.app.state.route_templates.get((request.method, request.scope.get('endpoint'))) or ''
    if f'{UPKEEP_ROUTES}/' in template or template.endswith(UPKEEP_ROUTES):
        return
    now = dt.datetime.now(dt.UTC)
    upkeep = admit(session, header, caller_actor(caller), now)
    bind_writer_stamp(session, upkeep.stamp)
    note_claims_at_admission(session, now)
    structlog.contextvars.bind_contextvars(upkeep_pass=upkeep.id)
