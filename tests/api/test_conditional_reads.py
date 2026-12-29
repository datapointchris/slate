"""An unchanged read answers 304, a commit the version counts answers 200 with a new body, and a claim ending moves the tag."""

import datetime as dt
import re
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
import time_machine
from fastapi import status
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import text
from structlog.testing import capture_logs

from slate.api import conditional_reads
from slate.api.answer_memo import ANSWER_MEMO
from slate.api.read_declarations import READ_DECLARATIONS
from slate.api.read_declarations import UNCOUNTED_WRITES
from slate.api.read_declarations import Clock
from slate.api.read_declarations import uncounted_writes_named
from slate.services import trail_marks
from slate.services.record_scores import SCORES
from tests.api.get_route_reads import AGENT_SESSION
from tests.api.get_route_reads import READS
from tests.api.get_route_reads import get_handlers
from tests.api.get_route_reads import route_reads
from tests.api.get_route_reads import seed
from tests.api.get_route_reads import statements_sent
from tests.api.get_route_reads import uncounted_reads
from tests.util import show_status_and_response

COMMENT = 'INSERT INTO comments (record_number, body) VALUES (:number, :body)'


@pytest.fixture
def seeded(committed_api, api):
    """The committed slate seeded with every kind of row a GET reads, and each GET route's reads of it."""
    now = dt.datetime.now(dt.UTC)
    names = seed(committed_api.client, committed_api.engine, now)
    handlers = get_handlers(api)
    return SimpleNamespace(api=committed_api, handlers=handlers, reads=route_reads(handlers, names), names=names, now=now)


@contextmanager
def scored_reads() -> Iterator[list[bool]]:
    """Whether a read took every score, which reads spend as a score takes it, at most `HELD_FOR` late."""
    took: list[bool] = []
    scores = SCORES.scores

    def taking(*args, **kwargs):
        took.append(True)
        return scores(*args, **kwargs)

    SCORES.scores = taking  # type: ignore[method-assign]
    try:
        yield took
    finally:
        del SCORES.scores


def test_every_get_route_declares_what_it_reads_and_a_read_of_each(api):
    handlers = get_handlers(api)
    assert sorted(name for name, handler in handlers.items() if handler not in READ_DECLARATIONS) == []
    assert sorted(set(handlers) ^ set(READS)) == []
    assert set(UNCOUNTED_WRITES) == uncounted_writes_named(), 'say in UNCOUNTED_WRITES which part of a tag each moves'


def test_a_tagged_route_that_reads_a_table_it_does_not_declare_fails(seeded):
    undeclared: dict[str, set[str]] = {}
    for read in seeded.reads:
        declared = READ_DECLARATIONS[seeded.handlers[read.handler]]
        ANSWER_MEMO.clear()
        with statements_sent(seeded.api.engine) as sent, scored_reads() as scored:
            response = seeded.api.client.get(read.url, headers=read.headers)
        assert response.status_code in (status.HTTP_200_OK, status.HTTP_410_GONE), (str(read), response.text[:400])
        if not declared.tagged:
            continue
        missing = uncounted_reads(sent) - declared.reads
        if scored and Clock.HELD_FOR not in declared.clocks:
            missing.add('a score, which takes spend up to HELD_FOR late')
        if missing:
            undeclared.setdefault(read.handler, set()).update(missing)
    assert undeclared == {}


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response


def filed(client, title: str) -> int:
    return ok(client.post('/issues', json={'autofix': False, 'title': title}), status.HTTP_201_CREATED).json()['issue']['number']


def idea_filed(client, title: str) -> int:
    return ok(client.post('/ideas', json={'title': title}), status.HTTP_201_CREATED).json()['idea']['number']


def title_listed(answer, number: int) -> str:
    return next(row['title'] for row in answer.json() if row['number'] == number)


def test_an_unchanged_read_answers_304_and_the_same_tag_after_a_write_answers_200_with_a_new_body(committed_api):
    client = committed_api.client
    number = filed(client, 'Answer an unchanged read with 304')
    first = ok(client.get('/records'))
    tag = first.headers['etag']

    with capture_logs() as lines:
        unchanged = client.get('/records', headers={'If-None-Match': tag})
    assert unchanged.status_code == status.HTTP_304_NOT_MODIFIED, show_status_and_response(unchanged)
    logged = next(line for line in lines if line['event'] == 'request_completed')
    assert (logged['read_answer'], logged['read_version']) == ('not_modified', tag)
    assert unchanged.content == b''
    assert unchanged.headers['etag'] == tag
    assert unchanged.headers['slate-feed-cursor'] == first.headers['slate-feed-cursor']

    ok(client.patch(f'/issues/{number}', json={'title': 'Answer a changed read with its new body'}))
    changed = ok(client.get('/records', headers={'If-None-Match': tag}))
    assert changed.headers['etag'] != tag
    assert title_listed(changed, number) == 'Answer a changed read with its new body'


def test_a_commit_above_the_watermark_behind_an_older_open_transaction_is_never_hidden_by_a_304(committed_api):
    client = committed_api.client
    number = idea_filed(client, 'Read past an older open transaction')
    with committed_api.engine.connect() as older:
        older.begin()
        older.execute(text(COMMENT), {'number': number, 'body': 'Committed late'})
        tag = ok(client.get(f'/ideas/{number}')).headers['etag']
        ok(client.patch(f'/ideas/{number}', json={'title': 'Committed above the watermark'}))
        above = ok(client.get(f'/ideas/{number}', headers={'If-None-Match': tag}))
        assert above.json()['title'] == 'Committed above the watermark'
        assert above.json()['comments'] == []
        tag = above.headers['etag']
        older.commit()
    late = ok(client.get(f'/ideas/{number}', headers={'If-None-Match': tag}))
    assert [comment['body'] for comment in late.json()['comments']] == ['Committed late']


def test_a_claim_that_ends_with_no_write_changes_the_tag(committed_api):
    client = committed_api.client
    number = filed(client, 'Hold a claim that runs out')
    held_at = dt.datetime.now(dt.UTC)
    with time_machine.travel(held_at, tick=False) as traveller:
        ok(client.post('/claims', json={'record': number, 'holder': 'claude-code/runs-out', 'minutes': 1}))
        holding = ok(client.get('/claims'))
        assert [claim['record']['number'] for claim in holding.json()] == [number]
        tag = holding.headers['etag']
        assert client.get('/claims', headers={'If-None-Match': tag}).status_code == status.HTTP_304_NOT_MODIFIED

        traveller.move_to(held_at + dt.timedelta(minutes=1, seconds=1))
        ran_out = ok(client.get('/claims', headers={'If-None-Match': tag}))
    assert ran_out.json() == []
    assert ran_out.headers['etag'] != tag


def test_only_a_get_on_a_tagged_route_reads_at_repeatable_read(committed_api):
    client = committed_api.client
    number = filed(client, 'Read in one snapshot')
    levels: dict[str, set[str | None]] = {}

    def send(name: str, method: str, url: str, **kwargs) -> None:
        def record(connection, _cursor, _statement, _parameters, _context, _executemany) -> None:
            levels.setdefault(name, set()).add(connection.get_execution_options().get('isolation_level'))

        event.listen(committed_api.engine, 'before_cursor_execute', record)
        try:
            assert client.request(method, url, **kwargs).status_code < 300
        finally:
            event.remove(committed_api.engine, 'before_cursor_execute', record)

    send('tagged GET', 'GET', '/labels')
    send('untagged GET', 'GET', '/changes')
    send('write', 'PATCH', f'/issues/{number}', json={'title': 'Write at READ COMMITTED'})
    assert levels == {'tagged GET': {'REPEATABLE READ'}, 'untagged GET': {None}, 'write': {None}}


# A route of each class the decision table reads, by what moves its tag.
ROUTE_CLASSES = {
    'trail': '/labels',
    'spend': '/totals?record={issue}',
    'day': '/focus/history',
    'held_for and spend': '/forecasts',
    'ends': '/claims',
    'every clock': '/ideas/{idea}',
    'untagged': '/changes',
}
TAGGED_CLASSES = frozenset(ROUTE_CLASSES) - {'untagged'}
SPEND_READERS = frozenset({'spend', 'held_for and spend'})

# The instant the table is read at: noon the day after the seed, so no seeded claim still holds.
TABLE_READ_AT = dt.timedelta(days=1)
TABLE_CLAIM_MINUTES = 5


@dataclass(frozen=True)
class TagRow:
    """A row of the decision table: a change between taking each class's tag and sending it back, and the classes that answer 200.

    `table` is the uncounted table, or `table.column`, the change writes, which the row checks moved.
    `starts` and `reads` are offsets from the table's instant to take the tags at and to send them at.
    `sent` makes the tag sent back from the one taken.
    """

    name: str
    moves: frozenset[str]
    change: Callable[[SimpleNamespace], None] | None = None
    table: str | None = None
    starts: dt.timedelta = dt.timedelta()
    reads: dt.timedelta = dt.timedelta()
    sent: Callable[[str], str] = lambda tag: tag


def report_amounts(table: SimpleNamespace) -> None:
    table.reports += 1
    reported = dt.datetime.now(dt.UTC) + dt.timedelta(milliseconds=table.reports)
    spent = (reported - dt.timedelta(minutes=1)).isoformat()
    moment = {'key': f'table-{table.reports}', 'spent_ts': spent, 'model': 'claude-opus-5-5', 'amounts': {'output': 99.0 + table.reports}}
    # A report moves its session's audited `usage_reported_ts` only at a later instant than the last, as any clock that runs does.
    with time_machine.travel(reported, tick=False):
        ok(table.client.put(f'/sessions/{AGENT_SESSION}/amounts', json={'moments': [moment]}))


def write_label(table: SimpleNamespace) -> None:
    table.labels += 1
    ok(table.client.post('/labels', json={'slug': f'table-{table.labels}', 'description': 'a label written'}), status.HTTP_201_CREATED)


def file_issue(table: SimpleNamespace) -> None:
    filed(table.client, 'Filed with its estimate')


def restore_onto_a_new_server(table: SimpleNamespace) -> None:
    table.patch.setattr(trail_marks, 'database_identity', lambda: func.concat(func.current_database(), ' restored'))


def release(table: SimpleNamespace) -> None:
    table.patch.setattr(conditional_reads, 'RELEASE', 'a-later-release')


def leave_a_finding(table: SimpleNamespace) -> None:
    owed = table.findings.pop()
    ok(table.client.post(f'/upkeep/passes/{table.upkeep}/leave', json={'findings': [owed], 'note': 'Left as it is'}))


def renew_the_lease(table: SimpleNamespace) -> None:
    ok(table.client.post(f'/upkeep/passes/{table.upkeep}/renew'))


def end_transactions_with_no_trail_row(table: SimpleNamespace) -> None:
    for _ in range(5):
        with table.engine.begin() as connection:
            connection.execute(text('SELECT pg_current_xact_id()'))


def check_fewer_transactions_back(table: SimpleNamespace) -> None:
    table.patch.setattr(conditional_reads, 'MOST_TRANSACTIONS_BEHIND', 2)
    end_transactions_with_no_trail_row(table)


def forged(tag: str) -> str:
    return re.sub(r'\.(\d+)\.', lambda found: f'.{int(found[1]) + 10**6}.', tag, count=1)


SPEND_TABLES = ('agent_sessions', 'cost_amounts', 'cost_moments', 'span_hour_amounts')
CLAIM_RUNS_OUT = dt.timedelta(minutes=TABLE_CLAIM_MINUTES)
TAG_ROWS = (
    TagRow('nothing written', frozenset()),
    TagRow('audit_trail: a label written', TAGGED_CLASSES, write_label, 'audit_trail'),
    *(TagRow(f'{name}: a session reports its amounts', SPEND_READERS, report_amounts, name) for name in SPEND_TABLES),
    TagRow('record_estimates: an issue filed', TAGGED_CLASSES, file_issue, 'record_estimates'),
    # An estimate holds its kinds once enough closed history spent, which the seed has not, so the row checks the estimate.
    TagRow('record_estimate_kinds: an issue filed, its estimate written', TAGGED_CLASSES, file_issue, 'record_estimates'),
    TagRow('feed_epochs: a restore onto a server started anew', TAGGED_CLASSES, restore_onto_a_new_server),
    TagRow('audit_trail_tables: a release', TAGGED_CLASSES, release),
    TagRow('upkeep_findings: a finding left', frozenset(), leave_a_finding, 'upkeep_findings'),
    TagRow(
        'upkeep_passes.lease_until_ts: a lease renewed',
        frozenset(),
        renew_the_lease,
        'upkeep_passes.lease_until_ts',
        starts=dt.timedelta(seconds=20),
        reads=dt.timedelta(seconds=20),
    ),
    TagRow('the next day', frozenset({'day', 'held_for and spend', 'ends', 'every clock'}), reads=dt.timedelta(days=1)),
    TagRow('two minutes on', frozenset({'held_for and spend', 'every clock'}), reads=dt.timedelta(minutes=2)),
    TagRow(
        'a claim runs out inside one minute',
        frozenset({'ends', 'every clock'}),
        starts=CLAIM_RUNS_OUT - dt.timedelta(seconds=10),
        reads=CLAIM_RUNS_OUT + dt.timedelta(seconds=10),
    ),
    TagRow('transactions that write no trail row', frozenset(), end_transactions_with_no_trail_row),
    TagRow('a tag further back than the transactions checked', TAGGED_CLASSES, check_fewer_transactions_back),
    TagRow('a forged tag, its watermark ahead', TAGGED_CLASSES, sent=forged),
    TagRow('a tag that does not parse', TAGGED_CLASSES, sent=lambda tag: 'W/"not-a-version"'),
)


def fingerprint(engine, name: str) -> str:
    table, _, column = name.partition('.')
    rows = f'{table}.{column}::text' if column else f'{table}::text'
    with engine.connect() as connection:
        return connection.scalar(text(f"SELECT md5(coalesce(string_agg({rows}, '|' ORDER BY {rows}), '')) FROM {table}"))


def answered(response) -> int | str:
    if 'etag' not in response.headers:
        return f'{response.status_code} untagged'
    return response.status_code


def test_each_change_moves_the_tag_of_each_route_class_that_reads_it(seeded, monkeypatch):
    client = seeded.api.client
    at = (seeded.now + TABLE_READ_AT).replace(hour=12, minute=0, second=30, microsecond=0)
    urls = {name: url.format(**seeded.names) for name, url in ROUTE_CLASSES.items()}
    table = SimpleNamespace(client=client, engine=seeded.api.engine, reports=0, labels=0, upkeep=None, findings=[], patch=None)
    observed: dict[str, dict[str, int | str]] = {}
    unmoved: list[str] = []
    with time_machine.travel(at, tick=False) as traveller:
        claimed = filed(client, 'Claimed until a minute boundary is near')
        ok(client.post('/claims', json={'record': claimed, 'holder': 'claude-code/table', 'minutes': TABLE_CLAIM_MINUTES}))
        upkeep = ok(client.post('/upkeep/passes', headers={'baggage': f'fleet.session.id={AGENT_SESSION}'}), status.HTTP_201_CREATED)
        table.upkeep = upkeep.json()['brief']['upkeep_pass']['id']
        table.findings = [finding['id'] for finding in ok(client.get(f'/upkeep/passes/{table.upkeep}')).json()['findings']]
        assert table.findings, 'the seeded pass computes a finding to leave'
        for row in TAG_ROWS:
            traveller.move_to(at + row.starts)
            tags = {name: ok(client.get(url)).headers.get('etag') for name, url in urls.items()}
            tags['untagged'] = tags['trail']
            before = None if row.table is None else fingerprint(table.engine, row.table)
            with monkeypatch.context() as patch:
                table.patch = patch
                if row.change is not None:
                    row.change(table)
                if row.table is not None and fingerprint(table.engine, row.table) == before:
                    unmoved.append(row.name)
                traveller.move_to(at + row.reads)
                observed[row.name] = {
                    name: answered(client.get(url, headers={'If-None-Match': row.sent(tags[name])})) for name, url in urls.items()
                }
    expected = {
        row.name: {name: '200 untagged' if name == 'untagged' else 200 if name in row.moves else 304 for name in ROUTE_CLASSES}
        for row in TAG_ROWS
    }
    assert unmoved == []
    assert observed == expected


def without_composed_at(body: Any, composed_at: str) -> Any:
    """The body with each value that names the instant it was composed at taken out, as `read_ts` does, which a held answer keeps."""
    if isinstance(body, dict):
        return {key: without_composed_at(value, composed_at) for key, value in body.items() if value != composed_at}
    if isinstance(body, list):
        return [without_composed_at(value, composed_at) for value in body if value != composed_at]
    return body


def first_difference(first: Any, second: Any, path: str = '') -> str:
    """Where two bodies first differ, as a path of keys and indexes."""
    if isinstance(first, dict) and isinstance(second, dict):
        for key in sorted(first.keys() | second.keys()):
            if first.get(key) != second.get(key):
                return first_difference(first.get(key), second.get(key), f'{path}.{key}')
    if isinstance(first, list) and isinstance(second, list) and len(first) == len(second):
        for index, (one, other) in enumerate(zip(first, second, strict=True)):
            if one != other:
                return first_difference(one, other, f'{path}[{index}]')
    return f'{path}: {str(first)[:60]} then {str(second)[:60]}'


def test_each_tagged_route_composed_at_two_instants_with_no_write_between_differs_only_where_its_tag_does(seeded):
    client = seeded.api.client
    start = seeded.now.replace(second=10, microsecond=0) + dt.timedelta(minutes=1)
    with seeded.api.engine.connect() as connection:
        expiry = connection.scalar(
            text('SELECT min(expires_ts) FROM claims WHERE ended_ts IS NULL AND expires_ts > :now'), {'now': seeded.now}
        )
    instants = (
        (start, start + dt.timedelta(seconds=30)),
        (start, start + dt.timedelta(minutes=3)),
        (start, start + dt.timedelta(days=1)),
        (expiry - dt.timedelta(seconds=1), expiry + dt.timedelta(seconds=1)),
    )
    tagged = [read for read in seeded.reads if read.accept is None and READ_DECLARATIONS[seeded.handlers[read.handler]].tagged]
    hidden: dict[str, list[str]] = {}
    for read in tagged:
        answers = {}
        for instant in sorted({instant for pair in instants for instant in pair}):
            ANSWER_MEMO.clear()
            with time_machine.travel(instant, tick=False):
                answer = ok(client.get(read.url))
            answers[instant] = (answer.headers['etag'], without_composed_at(answer.json(), instant.isoformat().replace('+00:00', 'Z')))
        for first, second in instants:
            (first_tag, first_body), (second_tag, second_body) = answers[first], answers[second]
            if first_body != second_body and first_tag == second_tag:
                moved = first_difference(first_body, second_body)
                hidden.setdefault(str(read), []).append(f'{first:%d %H:%M:%S} and {second:%d %H:%M:%S} at {moved}')
    assert hidden == {}
