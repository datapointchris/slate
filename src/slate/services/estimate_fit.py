"""A walk-forward backtest of the estimate's reference class, and the search that fits its seven constants by it.

The pattern is walk-forward validation, as Prophet's `cross_validation` and scikit-learn's
`TimeSeriesSplit` run it for a forecast. Each completed issue that closed in the window is a
target. Its history is every completed issue that closed before it, so the score never sees the
future. Its estimate is drawn from that history as `reference_class` and `deciles` in
`services/estimates.py` draw one, and scored against the weighted cost the issue spent. The fit is
a hyperparameter search for a k-nearest-neighbors model: k is `nearest`, and the six distance
weights are the metric.

A set's score is the median of |ln(p50 / spent)| over the targets, and the share of them whose cost
fell between p10 and p90. Only issues are scored, because six of the seven constants weigh a
difference between two issues. A completed issue with no close time cannot be ordered against
another, so it is neither a target nor history.

Scoring one set compares each target with every issue that closed before it. The latest 1,000 of
4,475 issues make about four million pairs. So `WalkForward` holds each pair's differences as
arrays, built once and read by every set it scores. The search is coordinate descent: it tries each
constant's candidates in turn while holding the others, keeps the best, and repeats until a round
moves nothing. It starts from the set in force, so a fitted set never scores worse over its window
than the set it replaces.

The CLI gives one request 30 seconds, so the search stops `ANSWER_WITHIN_SECONDS` after its request
began and keeps its best set so far. `fit_when_due` runs a fit at an upkeep finish once the newest
set is `FIT_EVERY` old, after the finish commits and in a transaction of its own. A fit that raises
is logged and warned, and the finish still answers.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from typing import Any

import numpy as np
import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.estimate import TOO_LITTLE_HISTORY
from slate.models.record import Kind
from slate.services.cost_amounts import weighted_cost
from slate.services.estimates import PARAM_NAMES
from slate.services.estimates import History
from slate.services.estimates import ReferenceClassParams
from slate.services.estimates import code_params
from slate.services.estimates import newest_params
from slate.services.estimates import read_history
from slate.services.row_limit import apply_row_limit
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

logger = structlog.get_logger()

# The span before the fit that a target closed in, so the fit follows how the work runs now.
FIT_WINDOW = dt.timedelta(days=90)
# The latest targets in the window that a fit scores, since a set's cost grows with targets times history. Over
# a synthetic history of 4,475 issues on one desk on 2026-12-30, the search converged in 4.6 s over 1,000 targets
# and in 17.7 s over all 4,470.
FIT_TARGETS = 1000
# How old the newest set grows before an upkeep finish fits again.
FIT_EVERY = dt.timedelta(days=7)
# How long after its request began the search stops and keeps its best set. The CLI gives one request 30
# seconds, and an upkeep finish spent up to 13 of them before its fit over the week to 2026-12-30.
ANSWER_WITHIN_SECONDS = 20.0
# A weekly fit that the finish left less search time than this waits for the next finish.
LEAST_SEARCH_SECONDS = 5.0
# The most rounds the search runs while each still moves a constant.
SEARCH_ROUNDS = 6
# The values the search tries for each distance weight, and for `nearest`. A distance ranks records
# only by the weights' ratios, so these reach a ratio of 16 between two weights, and 0 drops a difference.
# Each `nearest` is at least TOO_LITTLE_HISTORY, which `estimate_params` checks, so every candidate draws an estimate.
WEIGHT_CANDIDATES = (0.0, 0.25, 0.5, 1.0, 2.0, 4.0)
NEAREST_CANDIDATES = (5, 10, 20, 40, 80)
# How many targets one array of pairs holds, so a scored set adds a few MiB to the API's memory.
CHUNK_ROWS = 128
QUANTILES = (0.1, 0.5, 0.9)
# Takes the higher number first among records at one distance, as `reference_class` does, far below any real difference.
TIE_BREAK = 1e-7
# Each bit of a pair's discrete code, set where the two issues differ in that way.
OTHER_TYPE_BIT, OTHER_REPO_BIT, OTHER_LANDING_BIT, OTHER_MEMBERSHIP_BIT = 1, 2, 4, 8
# The code of a pair whose issue closed no earlier than the target, which every set draws at an infinite distance.
NOT_BEFORE = 16


@dataclass(frozen=True)
class Score:
    """How well one set estimated the targets: the median |ln(p50 / spent)|, and the share that p10 to p90 covered."""

    error: float
    coverage: float

    def rank(self) -> tuple[float, float]:
        """Lower error first, then wider coverage."""
        return self.error, -self.coverage


def codes_of(values: Sequence[object]) -> np.ndarray:
    """Each value as a small integer, equal where the values are equal."""
    seen: dict[object, int] = {}
    return np.array([seen.setdefault(value, len(seen)) for value in values], dtype=np.int32)


class WalkForward:
    """The completed issues that a backtest scores, held as arrays that no candidate set changes.

    The issues are sorted by close time. Each target's history is the issues before the first
    that closed when it did, so an issue closed at the same instant is never history. `pairs` holds,
    for each chunk of targets, which of four discrete ways each target differs from each issue in
    its history, and `NOT_BEFORE` against each issue outside it.
    """

    def __init__(
        self, history: History, closed: Mapping[int, dt.datetime], window: tuple[dt.datetime, dt.datetime], limit: int = FIT_TARGETS
    ) -> None:
        issues = sorted(
            (like for like in history.completed if like.kind == Kind.ISSUE and like.number in closed),
            key=lambda like: (closed[like.number], like.number),
        )
        closing = np.array([closed[like.number].timestamp() for like in issues], dtype=np.float64)
        self.before = np.searchsorted(closing, closing, side='left')
        self.cost = np.array([weighted_cost(history.amounts[like.number], history.weights.kinds) for like in issues], dtype=np.float64)
        self.log_paths = np.log2(np.array([like.paths for like in issues], dtype=np.float64) + 1)
        self.log_length = np.log2(np.array([like.description_length for like in issues], dtype=np.float64) + 1)
        numbers = np.array([like.number for like in issues], dtype=np.float64)
        self.tie_break = numbers / (numbers.max(initial=0) + 1) * TIE_BREAK
        start, end = (moment.timestamp() for moment in window)
        eligible = (closing >= start) & (closing <= end) & (self.cost > 0) & (self.before >= TOO_LITTLE_HISTORY)
        self.targets = np.flatnonzero(eligible)[-limit:]
        types = codes_of([like.type for like in issues])
        lands = codes_of([like.lands for like in issues])
        member = np.array([like.in_initiative for like in issues], dtype=bool)
        # Which repos each issue reaches, one column per repo, so one product finds every pair sharing one.
        columns = {repo: column for column, repo in enumerate(sorted({repo for like in issues for repo in like.repos}))}
        incidence = np.zeros((len(issues), len(columns)), dtype=np.float32)
        for row, like in enumerate(issues):
            incidence[row, [columns[repo] for repo in like.repos]] = 1
        no_repo = ~incidence.any(axis=1)
        self.pairs: list[tuple[np.ndarray, np.ndarray]] = []
        for first in range(0, len(self.targets), CHUNK_ROWS):
            rows = self.targets[first : first + CHUNK_ROWS]
            span = int(self.before[rows].max())
            shares_a_repo = ((incidence[rows] @ incidence[:span].T) > 0) | (no_repo[rows, None] & no_repo[None, :span])
            code = (types[rows, None] != types[None, :span]).astype(np.uint8) * OTHER_TYPE_BIT
            code |= (~shares_a_repo).astype(np.uint8) * OTHER_REPO_BIT
            code |= (lands[rows, None] != lands[None, :span]).astype(np.uint8) * OTHER_LANDING_BIT
            code |= (member[rows, None] != member[None, :span]).astype(np.uint8) * OTHER_MEMBERSHIP_BIT
            code[np.arange(span)[None, :] >= self.before[rows][:, None]] = NOT_BEFORE
            self.pairs.append((rows, code))

    def percentiles(self, params: ReferenceClassParams) -> np.ndarray:
        """Each target's p10, p50 and p90 weighted cost, drawn from its history with `params`, as three rows in target order."""
        discrete = np.full(NOT_BEFORE + 1, np.inf)
        for bits in range(NOT_BEFORE):
            discrete[bits] = (
                params.other_type * bool(bits & OTHER_TYPE_BIT)
                + params.other_repo * bool(bits & OTHER_REPO_BIT)
                + params.other_landing * bool(bits & OTHER_LANDING_BIT)
                + params.other_membership * bool(bits & OTHER_MEMBERSHIP_BIT)
            )
        ratios = [
            (weight * logs) for weight, logs in ((params.paths_ratio, self.log_paths), (params.length_ratio, self.log_length)) if weight
        ]
        # Two buffers that every chunk reuses, since a fresh array of this size per chunk costs more in page faults than in arithmetic.
        largest = max((code.size for _, code in self.pairs), default=0)
        far_buffer, gap_buffer = np.empty(largest), np.empty(largest)
        drawn_by_chunk = []
        for rows, code in self.pairs:
            span = code.shape[1]
            far, gap = (buffer[: code.size].reshape(code.shape) for buffer in (far_buffer, gap_buffer))
            np.take(discrete, code, out=far)
            for scaled in ratios:
                np.subtract(scaled[rows, None], scaled[None, :span], out=gap)
                far += np.abs(gap, out=gap)
            far -= self.tie_break[None, :span]
            nearest = min(params.nearest, span)
            drawn = np.quantile(self.cost[np.argpartition(far, nearest - 1, axis=1)[:, :nearest]], QUANTILES, axis=1)
            for short in np.flatnonzero(self.before[rows] < nearest):
                drawn[:, short] = np.quantile(self.cost[: self.before[rows[short]]], QUANTILES)
            drawn_by_chunk.append(drawn)
        return np.concatenate(drawn_by_chunk, axis=1)

    def score(self, params: ReferenceClassParams) -> Score:
        """Each target's estimate drawn from its history with `params`, scored against what it spent."""
        p10, p50, p90 = self.percentiles(params)
        spent = self.cost[self.targets]
        errors = np.abs(np.log(np.maximum(p50, np.finfo(np.float64).tiny) / spent))
        return Score(float(np.median(errors)), float(((p10 <= spent) & (spent <= p90)).mean()))


@dataclass(frozen=True)
class Search:
    """The best set the search found, its score, the starting set's score, and what the search spent."""

    best: ReferenceClassParams
    score: Score
    start_score: Score
    sets_scored: int
    seconds: float
    # True where a round moved nothing, false where the deadline or the last round stopped it first.
    converged: bool


def with_value(params: ReferenceClassParams, name: str, value: float) -> ReferenceClassParams:
    """`params` with the constant `name` set to `value`, a whole number for `nearest`."""
    changed: dict[str, Any] = {name: int(value) if name == 'nearest' else float(value)}
    return replace(params, **changed)


def search(
    score: Callable[[ReferenceClassParams], Score],
    start: ReferenceClassParams,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> Search:
    """Coordinate descent from `start`: each constant takes its best candidate while the others hold, round after round.

    A candidate replaces the value it would move only where it ranks strictly better. Among
    candidates that rank alike, the one nearest the value held wins, so no constant moves without
    evidence. Each set is scored once. Once `clock` passes `deadline`, the search tries no further
    constant and keeps the best set so far. The next fit starts from that set, so it goes on from there.
    """
    began = clock()
    scores: dict[ReferenceClassParams, Score] = {}

    def scored(params: ReferenceClassParams) -> Score:
        if params not in scores:
            scores[params] = score(params)
        return scores[params]

    current = replace(start, id=None)
    start_score = scored(current)

    def ended(converged: bool) -> Search:
        return Search(current, scored(current), start_score, len(scores), clock() - began, converged)

    for _ in range(SEARCH_ROUNDS):
        moved = False
        for name in PARAM_NAMES:
            if clock() > deadline:
                return ended(converged=False)
            held: float = getattr(current, name)
            candidates: tuple[float, ...] = NEAREST_CANDIDATES if name == 'nearest' else WEIGHT_CANDIDATES

            def rank_of(
                value: float, name: str = name, held: float = held, around: ReferenceClassParams = current
            ) -> tuple[float, float, float]:
                return (*scored(with_value(around, name, value)).rank(), abs(value - held))

            best = min((held, *candidates), key=rank_of)
            if best != held:
                current, moved = with_value(current, name, best), True
        if not moved:
            return ended(converged=True)
    return ended(converged=False)


@dataclass(frozen=True)
class Fit:
    """What one fit wrote, or None where it scored no issue, and the set in force before it."""

    row: models.EstimateParams | None
    previous: models.EstimateParams | None
    window: tuple[dt.datetime, dt.datetime]


def closed_issues(session: Session) -> dict[int, dt.datetime]:
    """Each completed issue's close time, by number, leaving out each whose close time slate never recorded."""
    query = select(models.Issue.number, models.Issue.closed_ts).where(
        models.Issue.status == 'completed', models.Issue.closed_ts.is_not(None)
    )
    return {number: closed for number, closed in session.execute(query) if closed is not None}


def fit(session: Session, fitted_by: str, now: dt.datetime, began: float) -> Fit:
    """Search for the set that estimates the window's completed issues best, and write it into force beside its score.

    `began` is when the request began, on `time.monotonic`, and the search stops `ANSWER_WITHIN_SECONDS` after it.
    """
    previous = newest_params(session)
    history = read_history(session)
    window = (now - FIT_WINDOW, now)
    building = time.monotonic()
    backtest = WalkForward(history, closed_issues(session), window)
    built = time.monotonic() - building
    if not len(backtest.targets):
        logger.info(
            'estimate_params_unscored', window_start=window[0].isoformat(), window_end=window[1].isoformat(), history=len(history.completed)
        )
        return Fit(None, previous, window)
    found = search(backtest.score, history.params, began + ANSWER_WITHIN_SECONDS)
    row = models.EstimateParams(
        fitted_by=fitted_by,
        **{name: getattr(found.best, name) for name in PARAM_NAMES},
        window_start_ts=window[0],
        window_end_ts=window[1],
        targets=len(backtest.targets),
        error=found.score.error,
        coverage=found.score.coverage,
        previous_params_id=history.params.id,
        previous_error=found.start_score.error,
        previous_coverage=found.start_score.coverage,
        sets_scored=found.sets_scored,
        search_seconds=found.seconds,
        search_converged=found.converged,
    )
    session.add(row)
    session.flush()
    logger.info(
        'estimate_params_fitted',
        estimate_params=row.id,
        previous=history.params.id,
        targets=row.targets,
        error=row.error,
        previous_error=row.previous_error,
        coverage=row.coverage,
        previous_coverage=row.previous_coverage,
        sets_scored=row.sets_scored,
        search_seconds=round(row.search_seconds, 3),
        arrays_seconds=round(built, 3),
        converged=row.search_converged,
    )
    return Fit(row, previous, window)


def fit_is_due(session: Session, now: dt.datetime) -> bool:
    newest = newest_params(session)
    return newest is None or newest.fitted_ts <= now - FIT_EVERY


def name_of(row: models.EstimateParams | None) -> str:
    return "the code's constants" if row is None else f'set {row.id}'


def report_fit(fitted: Fit, effects: WriteEffects) -> None:
    """Name what the fit wrote in the write's answer, or warn why it wrote nothing or stopped short."""
    row = fitted.row
    if row is None:
        effects.warn(
            WriteEffectCode.ESTIMATE_PARAMS_UNSCORED,
            f'No completed issue closed from {effects.moment(fitted.window[0])} to {effects.moment(fitted.window[1])} with a '
            f'recorded cost and {TOO_LITTLE_HISTORY} issues closed before it, so the set in force stays: {name_of(fitted.previous)}.',
        )
        return
    effects.did(
        WriteEffectCode.ESTIMATE_PARAMS_FITTED,
        f'Set {row.id} is in force: error {row.error:.3f} and coverage {row.coverage:.0%} over {row.targets} issues, where '
        f'{name_of(fitted.previous)} scored {row.previous_error:.3f} and {row.previous_coverage:.0%}.',
    )
    if not row.search_converged:
        effects.warn(
            WriteEffectCode.ESTIMATE_FIT_CUT_SHORT,
            f'The search stopped after {row.sets_scored} sets and {row.search_seconds:.0f} seconds, before a round moved no '
            'constant, so a later fit may find a better set.',
        )


def fit_when_due(session: Session, fitted_by: str, now: dt.datetime, began: float, effects: WriteEffects) -> None:
    """Fit in a transaction of its own where no set was fitted, or the newest is `FIT_EVERY` old. A failure is logged and warned.

    A request that began over `ANSWER_WITHIN_SECONDS - LEAST_SEARCH_SECONDS` ago fits nothing, so the next finish fits.
    """
    if time.monotonic() > began + ANSWER_WITHIN_SECONDS - LEAST_SEARCH_SECONDS:
        logger.info('estimate_fit_waits', request_seconds=round(time.monotonic() - began, 3))
        return
    try:
        if not fit_is_due(session, now):
            return
        fitted = fit(session, fitted_by, now, began)
        session.commit()
    except Exception:  # a fit only tunes later estimates, so its failure never fails the finish that ran it
        session.rollback()
        logger.exception('estimate_fit_failed')
        effects.warn(WriteEffectCode.ESTIMATE_FIT_FAILED, "The weekly fit of the estimate's constants failed, and the set in force stays.")
        return
    report_fit(fitted, effects)


def params_read(row: models.EstimateParams | None) -> schemas.EstimateParamsRead:
    """A fitted row as a read answers it, or the code's constants where `row` is None, with every field about a fit null."""
    values: object = code_params() if row is None else row
    answered = {key: getattr(values, key, None) for key in schemas.EstimateParamsRead.model_fields if key != 'fitted'}
    return schemas.EstimateParamsRead.model_validate({**answered, 'fitted': row is not None})


def params_history(session: Session, limit: int | None) -> Sequence[models.EstimateParams]:
    """Every fitted set, the newest first."""
    return session.scalars(apply_row_limit(select(models.EstimateParams).order_by(models.EstimateParams.id.desc()), limit)).all()
