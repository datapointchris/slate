"""The feed never serves a trail row written before its migration, whose transaction id it cannot know."""

from alembic import command
from sqlalchemy import text
from sqlalchemy.orm import Session

from slate.services.change_feed import read_feed

# The revision before the feed's, whose trail rows carry no transaction id.
BEFORE_THE_FEED = '8ceedf93e9c4'
TRAIL_ROW = "INSERT INTO audit_trail (table_name, record_id, operation, changes) VALUES ('issue_labels', :key, 'insert', '{}')"


def test_rows_written_before_the_migration_are_never_served(scratch_database):
    config, engine = scratch_database
    command.upgrade(config, BEFORE_THE_FEED)
    with engine.begin() as connection:
        connection.execute(text(TRAIL_ROW), {'key': 'before'})
    command.upgrade(config, 'head')
    with engine.begin() as connection:
        connection.execute(text(TRAIL_ROW), {'key': 'after'})

    with Session(engine) as session:
        page = read_feed(session, None, 100)
    # A migration after the feed's may write a lookup row of its own, which the feed serves.
    assert [row.record_id for row in page.rows if row.table_name == 'issue_labels'] == ['after']
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT xact_id FROM audit_trail WHERE record_id = 'before'")) is None
