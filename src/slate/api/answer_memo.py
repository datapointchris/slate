"""Each tagged answer composed, held as its encoded bytes, so one composition serves every caller at its version.

slate runs one replica, so the memo is in-process. It holds one answer per tag prefix, which
`conditional_reads.request_prefix` builds. Beside the answer it holds the version
it was composed at. A read whose version check finds nothing committed since takes the held bytes
and composes nothing. Readers that miss at one version board one composition, as
`record_scores.ScoresMemo` boards its readers, and each takes the bytes it answers.

The memo is one bounded pool that every client shares, so its total never grows with clients. It
admits an answer up to `ADMITS_UP_TO` encoded. A larger one keeps only its headers, which a 304
carries, and still goes to each reader aboard when it ends. Past `HOLDS_UP_TO` the answer served
longest ago leaves first. A reader waiting aboard holds no worker thread and no pooled connection,
and gives up its place under `connection_admission`, so a crowd of waiting readers never starves
the composition it waits on.
"""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace

from slate.services.trail_marks import TrailMark

# The request log's `response_bytes` over 2026-12-28 EST put `/initiatives/board` at 880,710 bytes
# at the median and 1,174,287 at most, and `/issues` at 1,604,140 and 4,041,336. So the board is
# always held, and the largest lists are composed each time until a field selection cuts them.
ADMITS_UP_TO = 2 * 1024 * 1024

# A quarter of the API pod's headroom under its 512 MiB limit, 536,870,912 bytes. The pod's
# `container_memory_usage_bytes` in `otel.otel_metrics_gauge` peaked at 448,376,832 bytes in the
# week from 2026-12-22 00:00 EST, at 2026-12-27 02:29:57 EST, leaving 88,494,080.
HOLDS_UP_TO = 22_123_520

# How long a reader aboard waits for the composition before it composes its own.
BOARDED_FOR_SECONDS = 60.0


@dataclass(frozen=True)
class HeldAnswer:
    """A 200 as it was sent: the version it was composed at, its media type, each header beside its body, and its bytes.

    `body` is None where the answer was larger than the memo admits, so only its headers are held.
    """

    marks: tuple[TrailMark, ...]
    media_type: str | None
    headers: tuple[tuple[str, str], ...]
    body: bytes | None

    @property
    def size(self) -> int:
        return len(self.body or b'') + sum(len(name) + len(value) for name, value in self.headers)

    def admitted(self, admits_up_to: int) -> HeldAnswer:
        """This answer as the memo holds it: whole up to `admits_up_to`, else its headers alone."""
        return self if self.body is None or len(self.body) <= admits_up_to else replace(self, body=None)


@dataclass
class Composition:
    """One composition at one version, which every reader that missed at that version boards.

    Each reader aboard waits on a future of its own event loop, so ending the composition from
    another thread or loop wakes each in its own. `answer` is None where the composition failed,
    or answered something other than a whole 200, and each reader aboard then composes its own.
    """

    guard: threading.Lock = field(default_factory=threading.Lock)
    ended: bool = False
    answer: HeldAnswer | None = None
    waiting: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[HeldAnswer | None]]] = field(default_factory=list)

    async def wait(self) -> HeldAnswer | None:
        loop = asyncio.get_running_loop()
        with self.guard:
            if self.ended:
                return self.answer
            future: asyncio.Future[HeldAnswer | None] = loop.create_future()
            self.waiting.append((loop, future))
        try:
            return await asyncio.wait_for(future, BOARDED_FOR_SECONDS)
        except TimeoutError:
            return None

    def has_readers_aboard(self) -> bool:
        with self.guard:
            return bool(self.waiting)

    def end(self, answer: HeldAnswer | None) -> None:
        with self.guard:
            self.ended = True
            self.answer = answer
            waiting, self.waiting = self.waiting, []
        for loop, future in waiting:
            loop.call_soon_threadsafe(settle, future, answer)


def settle(future: asyncio.Future[HeldAnswer | None], answer: HeldAnswer | None) -> None:
    if not future.done():
        future.set_result(answer)


Version = tuple[str, tuple[TrailMark, ...]]


class AnswerMemo:
    """The held answers by tag prefix, served longest ago first out, and the compositions boarding by version."""

    def __init__(self, holds_up_to: int = HOLDS_UP_TO, admits_up_to: int = ADMITS_UP_TO) -> None:
        self.holds_up_to = holds_up_to
        self.admits_up_to = admits_up_to
        self.guard = threading.Lock()
        self.held: OrderedDict[str, HeldAnswer] = OrderedDict()
        self.held_bytes = 0
        self.boarding: dict[Version, Composition] = {}

    def answer_at(self, prefix: str) -> HeldAnswer | None:
        """The answer held for `prefix`, which the caller serves only where nothing has committed since its marks."""
        with self.guard:
            answer = self.held.get(prefix)
            if answer is not None:
                self.held.move_to_end(prefix)
            return answer

    def board(self, prefix: str, marks: tuple[TrailMark, ...]) -> tuple[Composition, bool]:
        """The composition at this version, and whether the caller leads it, as the first reader to miss there."""
        version = (prefix, marks)
        with self.guard:
            composition = self.boarding.get(version)
            if composition is not None:
                return composition, False
            composition = self.boarding[version] = Composition()
            return composition, True

    def end(self, prefix: str, marks: tuple[TrailMark, ...], composition: Composition, answer: HeldAnswer | None) -> None:
        """Hold the leader's answer as the memo admits it, then hand it whole to every reader aboard."""
        with self.guard:
            if self.boarding.get((prefix, marks)) is composition:
                del self.boarding[(prefix, marks)]
            if answer is not None:
                self.hold(prefix, answer.admitted(self.admits_up_to))
        composition.end(answer if answer is not None and answer.body is not None else None)

    def hold(self, prefix: str, answer: HeldAnswer) -> None:
        if (replaced := self.held.pop(prefix, None)) is not None:
            self.held_bytes -= replaced.size
        if answer.size > self.holds_up_to:
            return
        self.held[prefix] = answer
        self.held_bytes += answer.size
        while self.held_bytes > self.holds_up_to:
            _, evicted = self.held.popitem(last=False)
            self.held_bytes -= evicted.size

    def clear(self) -> None:
        with self.guard:
            self.held.clear()
            self.held_bytes = 0


ANSWER_MEMO = AnswerMemo()
