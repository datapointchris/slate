"""The totals of the work over a record, a worklog, a repo and a window, each figure derived on read."""

import datetime as dt
from typing import Annotated

from pydantic import Field

from slate.schemas.record import RecordModel
from slate.schemas.record import RecordSummary
from slate.schemas.tokens import AmountsByKind


class TotalsScope(RecordModel):
    """What the totals cover, as the read named it. Each field left null narrows nothing."""

    record: RecordSummary | None = None
    worklog: str | None = None
    repo: str | None = None
    since: dt.datetime | None = None
    until: dt.datetime | None = None


class ModelTokens(RecordModel):
    """One model's messages and what they spent by kind, so a reader can price each kind at that model's rate."""

    model: str | None = None
    message_count: int
    amounts: AmountsByKind


class StepTotals(RecordModel):
    """The worklogs at one step that the scope reaches, with their sessions, messages and amounts by kind.

    `step` is null for the worklogs that name no step. A session that worked in two steps counts in
    both. `amounts` is null while no message that these worklogs held was reported.
    """

    step: str | None = None
    worklog_count: int
    session_count: int
    message_count: int
    amounts: AmountsByKind | None = None


class WorkTotals(RecordModel):
    """Worklogs, sessions, links, messages and amounts by kind over one scope.

    `docs/totals.md` says what each scope reaches and what each figure counts. `link_counts` holds
    every link kind, zero where the scope linked none. Each `amounts` holds every kind spent.
    `amounts` is null while no message in the scope was reported, so a scope nobody reported for
    never reads as having spent nothing. `amounts_outside_worklogs` is the part of `amounts` no
    worklog held. Only a scope naming no record, worklog or repo reaches that part, so it is null on
    every other scope.

    `by_step` splits the messages that a worklog held by that worklog's step, in the order shape,
    design, preflight, build, retro, with the worklogs naming no step last. Its amounts and
    `amounts_outside_worklogs` sum to `amounts`. `tokens_by_model` holds each model's messages and
    amounts.
    """

    scope: TotalsScope
    worklog_count: int
    session_count: int
    link_counts: Annotated[dict[str, int], Field(description="Each link kind's distinct refs, such as {'commit': 2}")]
    message_count: int
    amounts: AmountsByKind | None = None
    amounts_outside_worklogs: AmountsByKind | None = None
    tokens_by_model: list[ModelTokens]
    by_step: list[StepTotals]
