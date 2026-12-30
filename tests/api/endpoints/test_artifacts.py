import random
import struct
import zlib

import pytest
from fastapi import status

from slate.services.artifacts import ARTIFACT_MAX_BYTES
from slate.services.artifacts import content_digest
from tests.session_database import insert_test_data_transactional
from tests.util import show_status_and_response

PNG = {'Content-Type': 'image/png'}


@pytest.fixture
def client(txn_api_logged_in):
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues', 'issue_initiatives')
    return client


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def png(seed: int, side: int = 450) -> bytes:
    """A PNG of random pixels, which compression leaves near three bytes a pixel, so 450 a side is about 600 KB."""
    pixels = random.Random(seed).randbytes(side * side * 3)
    rows = b''.join(b'\x00' + pixels[row * side * 3 : (row + 1) * side * 3] for row in range(side))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    header = struct.pack('>IIBBBBB', side, side, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')


def issue_number(client) -> int:
    return next(row['number'] for row in ok(client.get('/issues')) if row['title'] == 'Ready bug with high priority')


def test_a_png_written_twice_reads_back_whole_and_a_second_becomes_version_2(client):
    record = issue_number(client)
    worklog = ok(client.post('/claims', json={'record': record, 'holder': 'claude-code/s1', 'session': 's1'}))['claim']['worklog']
    first, second = png(1), png(2)
    assert 550_000 < len(first) < 650_000

    written = ok(client.put(f'/artifacts/{record}/sketch', content=first, headers=PNG, params={'session': 's1'}), status.HTTP_201_CREATED)
    [version] = written['artifact']['versions']
    assert (version['version'], version['byte_count'], version['content_digest'], version['worklog']) == (
        1,
        len(first),
        content_digest(first),
        worklog,
    )
    again = ok(client.put(f'/artifacts/{record}/sketch', content=first, headers=PNG))
    assert ([warning['code'] for warning in again['warnings']], len(again['artifact']['versions'])) == (['artifact_unchanged'], 1)

    content = client.get(f'/artifacts/{record}/sketch/versions/1/content')
    assert (content.status_code, content.content, content.headers['content-type']) == (200, first, 'image/png')
    assert content.headers['etag'] == f'"{content_digest(first)}"'
    unchanged = client.get(f'/artifacts/{record}/sketch/versions/1/content', headers={'If-None-Match': content.headers['etag']})
    assert (unchanged.status_code, unchanged.content) == (status.HTTP_304_NOT_MODIFIED, b'')

    shot = ok(
        client.put(f'/artifacts/{record}/sketch', content=second, headers=PNG, params={'built_to': f'{record}/sketch@1'}),
    )['artifact']['versions'][-1]
    assert (shot['version'], shot['built_to']) == (2, f'{record}/sketch@1')
    assert client.get(f'/artifacts/{record}/sketch/versions/2/content').content == second
    assert client.get(f'/artifacts/{record}/sketch/versions/1/content').content == first
    newest = ok(
        client.put(
            f'/artifacts/{record}/screenshot',
            content=b'<svg/>',
            headers={'Content-Type': 'Image/SVG+XML'},
            params={'built_to': f'{record}/sketch'},
        ),
        201,
    )
    assert newest['artifact']['versions'][0]['built_to'] == f'{record}/sketch@2'

    [listed, *_] = ok(client.get('/artifacts', params={'record': record}))
    assert (listed['address'], listed['latest']['version'], listed['record']['number']) == (f'{record}/screenshot', 1, record)
    parts = ok(client.get(f'/records/{record}'))['record']['artifacts']
    assert [(part['name'], part['latest']['version'], part['latest']['content_type']) for part in parts] == [
        ('sketch', 2, 'image/png'),
        ('screenshot', 1, 'image/svg+xml'),
    ]


def test_a_write_past_the_cap_or_naming_nothing_writes_no_row(client):
    record = issue_number(client)
    past = b'\x00' * (ARTIFACT_MAX_BYTES + 1)
    declared = client.put(f'/artifacts/{record}/too-big', content=past, headers=PNG)
    assert (declared.status_code, f'at most {ARTIFACT_MAX_BYTES} bytes (8 MiB)' in declared.json()['message']) == (413, True)
    streamed = client.put(f'/artifacts/{record}/too-big', content=iter([past[: 2**20]] * 9), headers=PNG)
    assert (streamed.status_code, 'passes it' in streamed.json()['message']) == (413, True)

    nowhere = client.put(f'/artifacts/{record}/shot', content=b'x', headers=PNG, params={'built_to': f'{record}/no-such@1'})
    assert (nowhere.status_code, nowhere.json()['message']) == (422, f'built_to {record}/no-such@1 names no artifact')
    untyped = client.put(f'/artifacts/{record}/shot', content=b'x', headers={'Content-Type': ''})
    assert untyped.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, show_status_and_response(untyped)
    assert ok(client.get('/artifacts', params={'record': record})) == []
