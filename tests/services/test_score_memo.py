"""Every scored read takes one held derivation until a write commits, a late commit with an earlier trail id included."""

import datetime as dt

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from slate.services.record_scores import HELD_FOR
from slate.services.record_scores import SCORES
from slate.services.record_scores import score_all

LABEL = 'INSERT INTO issue_labels (slug, description) VALUES (:slug, :slug)'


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
    assert SCORES.held['UTC'].scores is held
