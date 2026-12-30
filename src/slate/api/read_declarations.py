"""What each GET route declares about its answer: the uncounted tables it reads and the clocks it reads, or why it answers untagged.

`mark_trail` counts every audited write but those in `TAKEN_ONCE_HELD_FOR_PASSES`, and the
tables and columns in `UNRECORDED_WRITES` leave no trail row at all. So the trail mark alone
versions an answer only where it reads none of those. A route names each one it reads in
`@versioned(reads=...)`, and `UNCOUNTED_WRITES` says which part of the tag moves when one is
written. A route reading one that no part of a tag follows answers untagged, through
`@answers_untagged`. `conditional_reads.py` builds the tag from the declaration, and
`docs/conditional-reads.md` says what each route declares and why.

A clock is an input that moves with no write: the day in the request's zone, the score's hold
window, and the earliest unended claim's expiry. A route names each one its answer reads.
"""

from collections.abc import Callable
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fastapi.routing import APIRoute
from starlette.requests import Request

from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.read_derivations import Derivation
from slate.services.trail_marks import TAKEN_ONCE_HELD_FOR_PASSES
from slate.services.trail_marks import UNRECORDED_WRITES


class TagPart(StrEnum):
    """The part of a tag that moves when an uncounted table is written."""

    TRAIL = 'trail'
    SPEND = 'spend'
    DATABASE = 'database'
    RELEASE = 'release'


@dataclass(frozen=True)
class UncountedWrite:
    """Which part of a tag a write to the table moves, and why, or None where no part does, so a route reading it answers untagged."""

    moves: TagPart | None
    why: str


# Each table, or `table.column`, whose writes the trail mark does not count. A test fails while
# `UNRECORDED_WRITES` or `TAKEN_ONCE_HELD_FOR_PASSES` names one missing here.
UNCOUNTED_WRITES: dict[str, UncountedWrite] = {
    'agent_sessions': UncountedWrite(TagPart.SPEND, "the spend mark counts this table's own trail rows"),
    'artifact_contents': UncountedWrite(TagPart.TRAIL, 'it is written beside its audited artifact_versions row'),
    'audit_trail': UncountedWrite(
        TagPart.TRAIL,
        'each of its rows is an audited write, which the trail mark counts, and a route reading the rows of a table'
        ' that the mark leaves out declares that table too',
    ),
    'audit_trail_tables': UncountedWrite(TagPart.RELEASE, 'only a migration writes it, and a migration ships in a release'),
    'cost_amounts': UncountedWrite(TagPart.SPEND, "it is written beside its session's audited usage_reported_ts"),
    'cost_moments': UncountedWrite(TagPart.SPEND, "it is written beside its session's audited usage_reported_ts"),
    'feed_epochs': UncountedWrite(
        TagPart.DATABASE, 'an epoch opens only where the trail is ahead of its server, on a restored database whose server started anew'
    ),
    'record_estimates': UncountedWrite(TagPart.TRAIL, 'it is written beside an audited write'),
    'record_estimate_kinds': UncountedWrite(TagPart.TRAIL, 'it is written beside an audited write'),
    'span_hour_amounts': UncountedWrite(TagPart.SPEND, 'its triggers write it beside cost_moments and cost_amounts'),
    'upkeep_findings': UncountedWrite(None, 'a finding is written with no audited row beside it'),
    'upkeep_passes.lease_until_ts': UncountedWrite(None, 'a renewal moves the lease with no audited row beside it'),
}


class Clock(StrEnum):
    """An input that moves an answer with no write."""

    DAY = 'day'
    HELD_FOR = 'held_for'
    ENDS = 'ends'


@dataclass(frozen=True)
class ReadDeclaration:
    """The uncounted tables a route's answer reads and the clocks it reads, or why it answers untagged."""

    reads: frozenset[str] = frozenset()
    clocks: frozenset[Clock] = frozenset()
    untagged_because: str | None = None

    @property
    def tagged(self) -> bool:
        return self.untagged_because is None

    def moves(self, part: TagPart) -> bool:
        """Whether a write to a table this route reads moves `part`."""
        return any(UNCOUNTED_WRITES[name].moves is part for name in self.reads)


# Each GET handler's declaration. A test fails while a GET route has none.
READ_DECLARATIONS: dict[Callable[..., Any], ReadDeclaration] = {}


def versioned[F: Callable[..., Any]](reads: Collection[str] = (), clocks: Collection[Clock] = ()) -> Callable[[F], F]:
    """Declare that the handler's answer reads `reads` of the uncounted tables and `clocks`, so its tag follows them."""
    unknown = set(reads) - set(UNCOUNTED_WRITES)
    if unknown:
        raise ValueError(f'{sorted(unknown)} are no uncounted writes; the trail mark already counts every other table')
    untaggable = sorted(name for name in reads if UNCOUNTED_WRITES[name].moves is None)
    if untaggable:
        raise ValueError(f'no part of a tag follows {untaggable}, so the route answers untagged through @answers_untagged')
    declaration = ReadDeclaration(frozenset(reads), frozenset(clocks))

    def declare(handler: F) -> F:
        READ_DECLARATIONS[handler] = declaration
        return handler

    return declare


def answers_untagged[F: Callable[..., Any]](because: str) -> Callable[[F], F]:
    """Declare that the handler answers every read whole and untagged, `because` no tag covers what it reads."""
    declaration = ReadDeclaration(untagged_because=because)

    def declare(handler: F) -> F:
        READ_DECLARATIONS[handler] = declaration
        return handler

    return declare


# Why a route answers untagged where a replay of production's traffic found its version unchanged too seldom. Each miss
# reads the version and then composes, so the version cost more than its 304s saved. docs/conditional-reads.md has the counts.
SELDOM_UNCHANGED = (
    'every audited write, each minute and each claim that ends move its version, so too few reads found it unchanged '
    'for their 304s to pay for reading the version on every miss'
)


def declaration_of(request: Request) -> ReadDeclaration | None:
    """The declaration of the route answering `request`, or None for a method other than GET or a route that declares none."""
    route = request.scope.get('route')
    if request.method != 'GET' or not isinstance(route, APIRoute):
        return None
    return READ_DECLARATIONS.get(route.endpoint)


def reads_at_one_snapshot(request: Request) -> bool:
    """Whether each of the request's transactions reads one REPEATABLE READ snapshot: a GET on a tagged route."""
    declared = declaration_of(request)
    return declared is not None and declared.tagged


# What a request selects of its route's answer where it names no `fields`.
WHOLE_ANSWER = '*'


@dataclass(frozen=True)
class VersionInputs:
    """The clocks and marks that a read of one selection joins to its tag."""

    clocks: frozenset[Clock]
    spend: bool


def version_inputs(declared: ReadDeclaration, needed: Collection[Derivation] = EVERY_DERIVATION) -> VersionInputs:
    """The clocks and marks that reading a selection of the route's answer depends on, given what composing it needs.

    The whole answer depends on every clock the route declares, and on the spend mark where it
    reads spend. A selection with no score drops the score's hold window, and one with no spend
    drops the spend mark.
    """
    clocks = declared.clocks if Derivation.SCORE in needed else declared.clocks - {Clock.HELD_FOR}
    return VersionInputs(clocks, declared.moves(TagPart.SPEND) and Derivation.SPEND in needed)


def uncounted_writes_named() -> set[str]:
    """Each table and column whose writes the trail mark does not count, as `trail_marks` names them."""
    return set(UNRECORDED_WRITES) | set(TAKEN_ONCE_HELD_FOR_PASSES)
