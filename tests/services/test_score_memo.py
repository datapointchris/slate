"""Every scored read takes one held derivation until a write commits, a late commit with an earlier trail id included.

A session's report commits too, and the derivation outlasts it.
"""

import datetime as dt
import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from slate.database.base import Base
from slate.models.record_change import RECORDED
from slate.services.record_scores import HELD_FOR
from slate.services.record_scores import SCORES
from slate.services.record_scores import score_all
from slate.services.trail_marks import UNRECORDED_WRITES

LABEL = 'INSERT INTO issue_labels (slug, description) VALUES (:slug, :slug)'
SESSION_REPORTED = 'INSERT INTO agent_sessions (id, usage_reported_ts) VALUES (:id, now())'


def test_reads_share_one_derivation_until_any_write_commits(committed_api):
    sessions = sessionmaker(bind=committed_api.engine, autoflush=False)
    now = dt.datetime.now(dt.UTC)

    def read(at: dt.datetime = now):
        with sessions() as session:
            return score_all(session, at, 'UTC')

    held = read()
    assert read() is held
    assert read(now + HELD_FOR + dt.timedelta(seconds=1)) is not held

    held = read()
    with committed_api.engine.connect() as late, committed_api.engine.connect() as early:
        late.begin()
        late.execute(text(LABEL), {'slug': 'committed-late'})
        with early.begin():
            early.execute(text(LABEL), {'slug': 'committed-first'})
        after_first = read()
        assert after_first is not held
        assert read() is after_first
        late.commit()
    assert read() is not after_first

    held = read()
    with sessions() as session:
        session.execute(text(LABEL), {'slug': 'own'})
        assert score_all(session, now, 'UTC') is not held
    assert SCORES.held['Etc/UTC'].scores is held

    with committed_api.engine.begin() as reporting:
        reporting.execute(text(SESSION_REPORTED), {'id': 'reported'})
    assert read() is held


def test_readers_holding_every_pooled_connection_still_get_their_scores(committed_api):
    engine = create_engine(committed_api.engine.url, pool_size=2, max_overflow=0, pool_timeout=1)
    sessions = sessionmaker(bind=engine, autoflush=False)
    now = dt.datetime.now(dt.UTC)
    every_connection_held = threading.Barrier(2)

    def read():
        with sessions() as session:
            session.execute(text('SELECT 1'))
            every_connection_held.wait()
            return score_all(session, now, 'UTC')

    try:
        with ThreadPoolExecutor(2) as readers:
            first, second = [reading.result() for reading in [readers.submit(read) for _ in range(2)]]
    finally:
        engine.dispose()
    assert first is second


def test_every_opt_out_from_the_trail_says_why_no_held_score_goes_stale():
    tables = Base.metadata.sorted_tables
    opted_out = {table.name for table in tables if not table.info.get(RECORDED, True)}
    for table in tables:
        opted_out |= {f'{table.name}.{column.name}' for column in table.columns if not column.info.get(RECORDED, True)}
    assert opted_out == set(UNRECORDED_WRITES), 'list each opt-out in UNRECORDED_WRITES with why its writes leave no held score stale'
