"""The growing list routes answer one page at a time, and a walk of the pages reads the whole list."""

import datetime as dt
import re

import pytest
from fastapi import status
from sqlalchemy import update

from slate import models
from slate.services.row_limit import PAGE_ROWS_MAX
from tests.test_data.synthetic_records import write_synthetic_records
from tests.util import show_status_and_response

RESOURCE = {'Accept': 'application/vnd.fleet.resource+json'}
NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


@pytest.fixture
def client(txn_api_logged_in):
    client, session = txn_api_logged_in
    write_synthetic_records(session, scale=2)
    return client, session


def listed_rows(body, listed: str) -> list:
    return body if isinstance(body, list) else body[listed]


def key(row: dict):
    return row.get('number', row.get('name'))


def walked(client, url: str, listed: str, headers: dict) -> tuple[list, set[int], int]:
    keys, totals, pages = [], set(), 0
    while url:
        response = client.get(url, headers=headers)
        assert response.status_code == status.HTTP_200_OK, show_status_and_response(response)
        keys += [key(row) for row in listed_rows(response.json(), listed)]
        totals.add(int(response.headers['X-Total-Count']))
        pages += 1
        link = NEXT.search(response.headers.get('Link', ''))
        url = f'http://testserver{link.group(1)}' if link else ''
    return keys, totals, pages


@pytest.mark.parametrize('headers', [{}, RESOURCE], ids=['default', 'resource'])
@pytest.mark.parametrize(
    ('route', 'listed'),
    [('/issues?status=all', 'items'), ('/initiatives?status=all', 'items'), ('/worklogs?state=all', 'items'), ('/queue?', 'queue')],
)
def test_a_walk_of_three_row_pages_reads_the_rows_one_whole_read_does(client, route, listed, headers):
    client, _ = client
    whole = [key(row) for row in listed_rows(client.get(route, headers=headers).json(), listed)]
    keys, totals, pages = walked(client, f'{route}&limit=3', listed, headers)
    assert (keys, totals, pages) == (whole, {len(whole)}, -(-len(whole) // 3))


def test_a_page_whose_earlier_rows_moved_answers_410_so_the_reader_starts_again(client):
    client, session = client
    first = client.get('/issues?limit=3')
    canceled = {'status': 'canceled', 'status_reason': 'not needed', 'closed_ts': dt.datetime.now(dt.UTC)}
    session.execute(update(models.Issue).where(models.Issue.number == first.json()[0]['number']).values(**canceled))
    session.commit()
    link = NEXT.search(first.headers['Link'])
    assert link is not None, first.headers
    moved = client.get(f'http://testserver{link.group(1)}')
    assert (moved.status_code, moved.json()['code']) == (status.HTTP_410_GONE, 'page_moved'), show_status_and_response(moved)


def test_a_read_with_no_limit_answers_one_bounded_page_and_a_larger_limit_is_refused(txn_api_logged_in):
    client, session = txn_api_logged_in
    write_synthetic_records(session, scale=30)
    session.commit()
    first = client.get('/issues?status=all')
    over = client.get(f'/issues?status=all&limit={PAGE_ROWS_MAX + 1}')
    shown = (len(first.json()), int(first.headers['X-Total-Count']) > PAGE_ROWS_MAX, 'rel="next"' in first.headers.get('Link', ''))
    assert shown == (PAGE_ROWS_MAX, True, True), show_status_and_response(first)
    assert over.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(over)
