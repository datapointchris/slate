"""One composition serves every reader aboard it, whatever the answer's size, and the memo holds what it admits."""

import asyncio

import pytest
from starlette.datastructures import MutableHeaders

from slate.api.answer_memo import ANSWER_MEMO
from slate.api.conditional_reads import SentAnswer
from slate.services.trail_marks import TrailMark

MARKS = (TrailMark('test-database', 7, 3),)


@pytest.fixture
def memo_admitting_8_bytes(monkeypatch):
    monkeypatch.setattr(ANSWER_MEMO, 'admits_up_to', 8)
    ANSWER_MEMO.clear()
    yield ANSWER_MEMO
    ANSWER_MEMO.clear()


def sent_in_two_chunks(composition) -> SentAnswer:
    sent = SentAnswer()
    sent.start(MutableHeaders(raw=[(b'content-type', b'application/json')]), composition)
    sent.add(b'0123456789', more=True)
    sent.add(b'abcdef', more=False)
    return sent


def test_a_reader_aboard_takes_an_answer_larger_than_the_memo_admits_and_the_memo_holds_its_headers(memo_admitting_8_bytes):
    async def scenario():
        composition, _ = memo_admitting_8_bytes.board('prefix', MARKS)
        aboard, leads = memo_admitting_8_bytes.board('prefix', MARKS)
        reader = asyncio.create_task(aboard.wait())
        await asyncio.sleep(0)
        memo_admitting_8_bytes.end('prefix', MARKS, composition, sent_in_two_chunks(composition).held(MARKS))
        return leads, await reader

    leads, taken = asyncio.run(scenario())

    assert (leads, taken.body) == (False, b'0123456789abcdef')
    held = memo_admitting_8_bytes.answer_at('prefix')
    assert (held.body, held.media_type) == (None, 'application/json')


def test_an_answer_larger_than_the_memo_admits_with_no_reader_aboard_keeps_none_of_its_body(memo_admitting_8_bytes):
    composition, _ = memo_admitting_8_bytes.board('prefix', MARKS)

    held = sent_in_two_chunks(composition).held(MARKS)

    assert held is not None and held.body is None
