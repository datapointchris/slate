"""Each request under `API_PREFIX` waits here, on the event loop, until the pool has a connection free for it.

A request holds its session's pooled connection from its first statement until its answer is sent.
In that time it waits more than once: for a worker thread to run its handler and another to
validate its answer, and on a score derivation that another request leads. When more requests are in
flight than the pool has connections, every worker thread can end up waiting on the pool while every
connection waits on a thread. Each checkout then fails at the pool's timeout, and its request
answers 500. A larger pool wedges the same way under a larger burst.

So the API admits as many requests at once as the pool holds connections, and the rest wait here,
holding no thread and no connection. anyio's 40 worker threads outnumber the admitted requests, so
an admitted request never waits long for a thread, and its checkout waits only on a connection that
another admitted request is using. A request that waits `ADMISSION_WAIT_SECONDS` answers 503 with
`Retry-After`, which the CLI retries. `/health` and `/ready` sit outside `API_PREFIX`, so a probe
answers while a burst waits.

A request that waits on something holding no connection, such as a composition it boarded, gives
its place up with `place_given_up` and takes one back after. `docs/connection-admission.md` has the
bursts measured with and without the gate.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from slate.api import API_PREFIX
from slate.api.error_answers import retry_later

logger = structlog.get_logger()

# How long a request waits for a place before it answers 503. The CLI sends a read up to
# `requestAttempts` times within `apiRequestTimeout`, in cli/internal/cli/, and pauses
# `RETRY_AFTER_SECONDS` between tries. Every try's wait and the pauses between them fit inside that
# timeout, so a read refused on every try still shows the gate's message. test_connection_admission.py
# fails a wait that does not fit. The wait stays below the most that fits, so a last try admitted
# near the end of its wait still has time to answer.
ADMISSION_WAIT_SECONDS = 6.0

# The keys of `request.state` that hold the request's place and the milliseconds it waited for places, which the request log reads.
ADMISSION_STATE = 'admission'
ADMISSION_WAIT_STATE = 'admission_wait_ms'


class NoPlaceFree(Exception):
    """A request that found no place within the wait, answered 503 by `answer`."""

    def __init__(self, places: int, waited_seconds: float) -> None:
        super().__init__(f'all {places} of the API database connections stayed busy for {waited_seconds:g} s')
        self.places = places
        self.waited_seconds = waited_seconds

    def answer(self) -> Response:
        """The API's error answer, telling the caller when to try again."""
        return retry_later(str(self))


class ConnectionAdmission:
    """Admits `places` requests under `API_PREFIX` at once, and answers 503 to one that waits `wait_seconds` for a place."""

    def __init__(self, app: ASGIApp, places: int, wait_seconds: float = ADMISSION_WAIT_SECONDS) -> None:
        self.app = app
        self.places = places
        self.free = asyncio.Semaphore(places)
        self.wait_seconds = wait_seconds

    async def take(self, state: dict[str, Any]) -> None:
        """Wait for a place, adding the wait to the request's `admission_wait_ms` whether a place came or not."""
        began = time.perf_counter()
        try:
            async with asyncio.timeout(self.wait_seconds):
                await self.free.acquire()
        except TimeoutError:
            raise NoPlaceFree(self.places, self.wait_seconds) from None
        finally:
            waited_ms = (time.perf_counter() - began) * 1000
            state[ADMISSION_WAIT_STATE] = round(state.get(ADMISSION_WAIT_STATE, 0) + waited_ms, 2)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or not scope['path'].startswith(f'{API_PREFIX}/'):
            await self.app(scope, receive, send)
            return
        state = scope.setdefault('state', {})
        try:
            await self.take(state)
        except NoPlaceFree as refused:
            logger.warning('request_refused_admission', path=scope['path'], places=self.places, waited_seconds=self.wait_seconds)
            await refused.answer()(scope, receive, send)
            return
        place = state[ADMISSION_STATE] = Place(self, state)
        try:
            await self.app(scope, receive, send)
        finally:
            place.give_up()


class Place:
    """One admitted request's place, given up while the request waits on what holds no connection."""

    def __init__(self, admission: ConnectionAdmission, state: dict[str, Any]) -> None:
        self.admission = admission
        self.state = state
        self.held = True

    def give_up(self) -> None:
        if self.held:
            self.held = False
            self.admission.free.release()

    async def take_back(self) -> None:
        await self.admission.take(self.state)
        self.held = True


@asynccontextmanager
async def place_given_up(request: Request) -> AsyncIterator[None]:
    """Give the request's place to another while the body waits, then wait for one again, raising `NoPlaceFree` where none comes.

    A request the gate never admitted, such as one a test sends past it, has no place to give up.
    """
    place = getattr(request.state, ADMISSION_STATE, None)
    if not isinstance(place, Place):
        yield
        return
    place.give_up()
    yield
    await place.take_back()


async def refused_a_place(request: Request, exc: Exception) -> Response:
    """The handler for a request that gave its place up and found none free again."""
    if not isinstance(exc, NoPlaceFree):
        raise exc
    logger.warning('request_refused_admission', path=request.url.path, places=exc.places, waited_seconds=exc.waited_seconds)
    return exc.answer()
