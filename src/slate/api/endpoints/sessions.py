"""Agent sessions: each one's read, and the report that replaces what the session spent.

`slate sessions report` sends a reporter's JSON report here, as amounts by kind. Any agent sends
its own the same way, in whatever kinds it counts.
"""

import datetime as dt
from typing import Annotated

import structlog
from fastapi import APIRouter
from fastapi import Depends
from fastapi import status

from slate import models
from slate import schemas
from slate.api.callers import DbSession
from slate.api.exceptions import NotFoundException
from slate.api.read_declarations import Clock
from slate.api.read_declarations import versioned
from slate.services.session_usage import replace_amounts
from slate.services.session_usage import session_view
from slate.services.write_effects import Effects
from slate.tracing.named_work import name_agent_session

logger = structlog.get_logger()
router = APIRouter()


def path_session(id: str, session: DbSession) -> models.AgentSession:
    name_agent_session(id)
    agent = session.get(models.AgentSession, id)
    if agent is None:
        raise NotFoundException('session', id, logger)
    return agent


SessionFromPath = Annotated[models.AgentSession, Depends(path_session)]


@router.get('/{id}', response_model=schemas.AgentSession, status_code=status.HTTP_200_OK)
@versioned(reads={'agent_sessions', 'cost_amounts', 'cost_moments'}, clocks={Clock.ENDS})
def read_one(agent: SessionFromPath, session: DbSession):
    """One agent session, with what it spent by kind in all, in each worklog span, and outside every worklog."""
    return session_view(session, agent, dt.datetime.now(dt.UTC))


@router.put('/{id}/amounts', response_model=schemas.SessionWritten, status_code=status.HTTP_200_OK)
def report_amounts(id: str, request: schemas.SessionAmountsReport, session: DbSession, effects: Effects):
    """Replace what the session spent with the report's, one entry per moment with its amount in each kind.

    Each moment goes to the worklog span the session was in when it was spent, or to the session
    alone outside every span. A kind that the weights in force leave out is kept at weight 0, and
    warns. A session slate has not seen is recorded. Reporting the same moments again changes
    nothing and warns, so a session reports as often as it likes.
    """
    name_agent_session(id)
    now = dt.datetime.now(dt.UTC)
    agent = replace_amounts(session, id, request, now, effects)
    session.commit()
    session.refresh(agent)
    return effects.answer(schemas.SessionWritten, session=session_view(session, agent, now))
