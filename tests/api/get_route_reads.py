"""A slate seeded with every kind of row a GET reads, one read of each GET route, and the statements each read sends.

The conditional-read tests send each read here and compare what it reads with what its route
declares. A read is sent under every media type its route answers.
"""

import datetime as dt
import re
import sys
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import FrameType
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.routing import iter_route_contexts
from sqlalchemy import Engine
from sqlalchemy import event
from sqlalchemy.orm import Session

from slate.api.read_declarations import UNCOUNTED_WRITES
from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.api.resource_answers import RESOURCE_ROUTES
from tests.test_data.synthetic_records import write_synthetic_records

TOKEN_WEIGHTS = """
cost:
  unit: input-token-equivalents
  basis: a test
  kinds: {uncached_input: 1.0, cache_write: 1.25, cache_read: 0.1, output: 5.0}
"""

AGENT_SESSION = 'conditional-reads-session'

# Each GET route's reads, by `<router module>.<handler>`, with the seeded record each names in braces.
READS: dict[str, tuple[str, ...]] = {
    'artifacts.read': ('/artifacts/{issue}/sketch',),
    'artifacts.read_content': ('/artifacts/{issue}/sketch/versions/1/content',),
    'artifacts.read_many': ('/artifacts?record={issue}',),
    'changes.read': ('/changes',),
    'checks.read_due': ('/checks/due',),
    'claims.read_many': ('/claims', '/claims?state=expired', '/claims?state=ended', '/claims?changed_since={since}'),
    'comments.read_many': ('/comments?record={issue}',),
    'cost_rates.read_in_force': ('/cost-rates',),
    'documents.read_many': ('/documents', '/documents?record={issue}'),
    'documents.read_one': ('/documents/{issue}/design',),
    'estimate_params.read_history': ('/estimate-params/history',),
    'estimate_params.read_in_force': ('/estimate-params',),
    'focus.read_history': ('/focus/history',),
    'focus.read_standing': ('/focus',),
    'focus.read_usage': ('/focus/usage',),
    'forecasts.read_forecast': ('/forecasts', '/forecasts?by=pursuit'),
    'ideas.read_many': ('/ideas',),
    'ideas.read_one': ('/ideas/{idea}',),
    'initiatives.read_board': ('/initiatives/board',),
    'initiatives.read_board_text': ('/initiatives/board/text',),
    'initiatives.read_many': ('/initiatives',),
    'initiatives.read_one': ('/initiatives/{initiative}', '/initiatives/{initiative}?changes=5'),
    'initiatives.read_progress': ('/initiatives/progress',),
    'initiatives.read_scenarios': ('/initiatives/{initiative}/scenarios',),
    'initiatives.read_shared_paths': ('/initiatives/shared-paths',),
    'initiatives.read_steps': ('/initiatives/{initiative}/steps',),
    'issues.read_many': ('/issues', '/issues?status=all'),
    'issues.read_one': ('/issues/{issue}', '/issues/{issue}?changes=5'),
    'issues.read_ready': ('/issues/ready',),
    'issues.read_steps': ('/issues/{issue}/steps',),
    'labels.read_many': ('/labels',),
    'labels.read_one': ('/labels/{label}',),
    'pursuits.read_many': ('/pursuits',),
    'pursuits.read_one': ('/pursuits/{pursuit}', '/pursuits/{pursuit}?changes=5'),
    'pursuits.read_roadmap': ('/pursuits/{pursuit}/roadmap',),
    'queue.board': ('/queue/board',),
    'queue.read': ('/queue',),
    'records.read_batch': ('/records/batch?number={issue}&number={initiative}&number={idea}&number={pursuit}',),
    'records.read_changes': ('/records/{issue}/changes',),
    'records.read_checks': ('/records/{checked}/checks',),
    'records.read_many': ('/records',),
    'records.read_one': (
        '/records/{issue}',
        '/records/{initiative}',
        '/records/{idea}',
        '/records/{pursuit}',
        '/records/{issue}?changes=5',
    ),
    'records.read_placed_scores': ('/records/placed-scores?since={since}',),
    'repos.read_board': ('/repos/board',),
    'sessions.read_one': ('/sessions/{session}',),
    'tags.read_many': ('/tags',),
    'tags.read_one': ('/tags/{tag}',),
    'totals.read_totals': ('/totals?record={issue}', '/totals?worklog={worklog}', '/totals?repo=', '/totals?since={since}'),
    'upkeep.read_brief': ('/upkeep/passes/{upkeep}/brief',),
    'upkeep.read_many': ('/upkeep/passes',),
    'upkeep.read_one': ('/upkeep/passes/{upkeep}',),
    'upkeep.read_pending': ('/upkeep/pending',),
    'vocabulary.read': ('/vocabulary',),
    'weights.read_history': ('/weights/history',),
    'weights.read_in_force': ('/weights',),
    'worklogs.read_current': ('/worklogs/current?session={session}',),
    'worklogs.read_many': ('/worklogs', '/worklogs?state=expired', '/worklogs?state=ended', '/worklogs?changed_since={since}'),
    'worklogs.read_one': ('/worklogs/{worklog}',),
}


def handler_name(handler: Callable[..., Any]) -> str:
    return f'{handler.__module__.rsplit(".", 1)[-1]}.{handler.__name__}'


def get_handlers(api: FastAPI) -> dict[str, Callable[..., Any]]:
    """Each resource route's GET handler, by `<router module>.<handler>`."""
    handlers = {}
    for context in iter_route_contexts(api.routes):
        route = context.original_route
        if isinstance(route, APIRoute) and 'GET' in (route.methods or ()) and route.endpoint.__module__.startswith('slate.api.endpoints'):
            handlers[handler_name(route.endpoint)] = route.endpoint
    return handlers


@dataclass(frozen=True)
class RouteRead:
    """One request a test sends: the handler that answers it, its path and query, and its `Accept`."""

    handler: str
    url: str
    accept: str | None

    @property
    def headers(self) -> dict[str, str]:
        return {} if self.accept is None else {'Accept': self.accept}

    def __str__(self) -> str:
        return f'{self.url} [{self.accept or "json"}]'


def route_reads(handlers: dict[str, Callable[..., Any]], seeded: dict[str, str]) -> list[RouteRead]:
    reads: list[RouteRead] = []
    for name, urls in READS.items():
        accepts = (None, RESOURCE_MEDIA_TYPE) if handlers[name] in RESOURCE_ROUTES else (None,)
        reads.extend(RouteRead(name, url.format(**seeded), accept) for url in urls for accept in accepts)
    return reads


def ok(response, code=200) -> Any:
    assert response.status_code == code, (response.status_code, response.text[:400])
    return response.json() if response.content else None


def seed(client, engine: Engine, now: dt.datetime) -> dict[str, str]:
    """Synthetic records at scale 1, then each other row a GET reads: a session's spend, a document, a comment, a label, a tag, a
    focus and an upkeep pass. Answers each name a read's URL fills."""
    ok(client.put('/weights', json={'file': TOKEN_WEIGHTS}))
    with Session(engine, autoflush=False) as session:
        written = write_synthetic_records(session, 1, now)
        session.commit()
    issue = written.issues[0]
    # A hold that carries the session, so the session's span sits under a claim that runs out with no write.
    hold = {'record': issue, 'holder': f'claude-code/{AGENT_SESSION}', 'session': AGENT_SESSION, 'step': 'build', 'minutes': 60}
    worklog = ok(client.post('/claims', json=hold))['claim']['worklog']
    spent = (now - dt.timedelta(minutes=5)).isoformat()
    moment = {'key': 'm1', 'spent_ts': spent, 'model': 'claude-opus-5-5', 'amounts': {'output': 141.0, 'cache_read': 2000.0}}
    ok(client.put(f'/sessions/{AGENT_SESSION}/amounts', json={'moments': [moment]}))
    ok(client.put(f'/documents/{issue}/design', json={'kind': 'design', 'body': 'How.'}), 201)
    ok(client.put(f'/artifacts/{issue}/sketch', content=b'PNG', headers={'Content-Type': 'image/png'}), 201)
    ok(client.post('/comments', json={'record': issue, 'body': 'Read it back.'}), 201)
    ok(client.post('/labels', json={'slug': 'conditional-reads', 'description': 'a label to read'}), 201)
    ok(client.post('/tags', json={'name': 'conditional-reads', 'description': 'a tag to read'}), 201)
    until = (now + dt.timedelta(days=7)).date().isoformat()
    ok(
        client.put(
            '/focus', json={'statement': 'Read less', 'until_date': until, 'shares': [{'pursuit': written.pursuits[0], 'share': 0.5}]}
        )
    )
    opened = ok(client.post('/upkeep/passes', headers={'baggage': f'fleet.session.id={AGENT_SESSION}'}), 201)
    upkeep = opened['brief']['upkeep_pass']['id']
    return {
        'issue': str(issue),
        'initiative': str(written.initiatives[0]),
        'idea': str(written.ideas[0]),
        'pursuit': str(written.pursuits[0]),
        'checked': str(next(iter(written.verdicts.values()))[0]),
        'worklog': worklog,
        'session': AGENT_SESSION,
        'label': 'conditional-reads',
        'tag': 'conditional-reads',
        'upkeep': str(upkeep),
        'since': (now - dt.timedelta(days=2)).isoformat().replace('+00:00', 'Z'),
    }


def reading_the_version() -> bool:
    """Whether the statement comes from the version read itself, which `conditional_reads` sends before the handler runs."""
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_filename.endswith('conditional_reads.py'):
            return True
        frame = frame.f_back
    return False


@contextmanager
def statements_sent(engine: Engine) -> Iterator[list[str]]:
    """Each statement the engine sends inside the block, but the version's own."""
    sent: list[str] = []

    def record(_connection, _cursor, statement, _parameters, _context, _executemany) -> None:
        if not reading_the_version():
            sent.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        yield sent
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def uncounted_reads(statements: list[str]) -> set[str]:
    """Each uncounted table, or `table.column`, that the statements name."""
    found = set()
    for name in UNCOUNTED_WRITES:
        table, _, column = name.partition('.')
        pattern = re.compile(rf'\b{column or table}\b')
        if any(pattern.search(statement) for statement in statements):
            found.add(name)
    return found
