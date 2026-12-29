"""Utility functions for testing."""

import logging
import re

import httpx2
from fastapi import status
from sqlalchemy import func
from sqlalchemy import update
from sqlalchemy.sql import select

from slate.api.endpoints import records
from slate.config import Settings
from slate.database.session import create_session
from slate.models.record import Record

logger = logging.getLogger(__name__)
logger.info('testing util loaded')


def log_all_table_items(table_name, model, settings: Settings, model_attribute=None):
    with create_session(settings) as session:
        all_table_items = session.execute(select(model)).scalars().all()
        items = [getattr(item, model_attribute) if model_attribute else item for item in all_table_items]
        logger.warning(f'ALL {table_name.upper()}: {", ".join(items)}')


def show_status_and_response(response: httpx2.Response) -> dict[str, str]:
    """Convert status code to description and return response if any."""
    d = {}
    try:
        for attr in dir(status):
            code = attr.split('_')[1]
            d[int(code)] = attr
    except ValueError:
        logger.warning('Failed to convert status code to description')
        d = {response.status_code: 'UNKNOWN'}
    try:
        content = response.json()
    except (ValueError, TypeError) as e:
        logger.warning(f'error decoding response content: {e}')
        content = '<no response content>'

    return {d.get(response.status_code, 'UNKNOWN'): content}


def check_step(client, record: int, step: str) -> None:
    """Check a step on the record by opening a worklog of it and finishing it."""
    opened = client.post('/worklogs', json={'record': record, 'opened_by': 'chris', 'step': step})
    assert opened.status_code == status.HTTP_201_CREATED, show_status_and_response(opened)
    finished = client.post(f'/worklogs/{opened.json()["worklog"]["name"]}/finish', json={'finished_by': 'chris'})
    assert finished.status_code == status.HTTP_200_OK, show_status_and_response(finished)


def place_scores(session, placed: dict[int, float]) -> None:
    """Write each record's placed score as an upkeep finish would, so a test orders the queue without running a pass."""
    for number, score in placed.items():
        session.execute(update(Record).where(Record.number == number).values(placed_score=score, placed_ts=func.now()))
    session.flush()


def verify_page_title(response, title):
    """Check that the title is present in the response text."""
    # Match <title>, any whitespace/newlines, the title, and </title>
    found_title = None
    pattern = rf'<title>\s*{re.escape(title)}\s*</title>'
    if match := re.search(pattern, response.text):
        found_title = match.group(0).removeprefix('<title>').removesuffix('</title>').strip()
    assert title == found_title, f'expected title: {title}, found: {found_title}'


def break_batch_composers_on(monkeypatch, failing: int) -> None:
    """Break both of the batch read's composers on one record, as a record that its read cannot compose."""

    def breaking(compose):
        def composed(session, record, *args, **kwargs):
            if record.number == failing:
                raise RuntimeError('a composer broke on this record')
            return compose(session, record, *args, **kwargs)

        return composed

    for name in ('record_read', 'record_resource'):
        monkeypatch.setattr(records, name, breaking(getattr(records, name)))
