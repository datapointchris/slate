"""The gate in front of the pool: a request past its places waits, then answers 503, and a probe never waits."""

import asyncio
import json

from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.requests import Request
from starlette.types import Message
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from slate.api import API_PREFIX
from slate.api.connection_admission import RETRY_AFTER_SECONDS
from slate.api.connection_admission import ConnectionAdmission
from slate.api.connection_admission import place_given_up
from tests.conftest import transactional_api_client


class HeldOpen:
    """An app that answers 200 once `released` is set, and gives its place up first where `gives_up` is set."""

    def __init__(self) -> None:
        self.released = asyncio.Event()
        self.entered = asyncio.Event()
        self.gives_up = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.entered.set()
        if self.gives_up:
            async with place_given_up(Request(scope)):
                await self.released.wait()
        else:
            await self.released.wait()
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'{}'})


async def answer_of(app: ConnectionAdmission, path: str) -> tuple[int, dict[str, str], bytes]:
    sent: list[Message] = []

    async def receive() -> Message:
        return {'type': 'http.request', 'body': b''}

    async def send(message: Message) -> None:
        sent.append(message)

    await app({'type': 'http', 'method': 'GET', 'path': path, 'headers': [], 'query_string': b''}, receive, send)
    headers = {name.decode(): value.decode() for name, value in sent[0].get('headers', [])}
    return sent[0]['status'], headers, b''.join(message.get('body', b'') for message in sent[1:])


def test_a_request_past_every_place_answers_503_with_retry_after_while_a_probe_answers():
    async def scenario():
        inner = HeldOpen()
        gate = ConnectionAdmission(inner, places=1, wait_seconds=0.05)
        holding = asyncio.create_task(answer_of(gate, f'{API_PREFIX}/initiatives/board'))
        await inner.entered.wait()
        refused = await answer_of(gate, f'{API_PREFIX}/records')
        probe = asyncio.create_task(answer_of(gate, '/health'))
        inner.released.set()
        return refused, await probe, await holding

    (status, headers, body), probe, held = asyncio.run(scenario())

    assert (status, headers['retry-after'], json.loads(body)['error']) == (503, str(RETRY_AFTER_SECONDS), 'Service Unavailable')
    assert (probe[0], held[0]) == (200, 200)


def test_a_request_that_gives_its_place_up_while_it_waits_lets_the_next_one_in():
    async def scenario():
        inner = HeldOpen()
        inner.gives_up = True
        gate = ConnectionAdmission(inner, places=1, wait_seconds=1)
        waiting = asyncio.create_task(answer_of(gate, f'{API_PREFIX}/initiatives/board'))
        await inner.entered.wait()
        inner.entered.clear()
        second = asyncio.create_task(answer_of(gate, f'{API_PREFIX}/initiatives/board'))
        await inner.entered.wait()
        inner.released.set()
        return await waiting, await second

    first, second = asyncio.run(scenario())

    assert (first[0], second[0]) == (200, 200)


def test_a_checkout_that_waits_past_the_pool_timeout_answers_503_with_retry_after(api):
    def pool_exhausted():
        raise PoolTimeoutError('QueuePool limit of size 5 overflow 10 reached, connection timed out, timeout 30.00')

    with transactional_api_client(api, caller=pool_exhausted) as (client, _):
        response = client.get('/labels')

    assert (response.status_code, response.headers['retry-after']) == (503, str(RETRY_AFTER_SECONDS))
