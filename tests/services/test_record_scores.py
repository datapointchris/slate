import datetime as dt
import math

import pytest

from slate import schemas
from slate.models.record import Kind
from slate.services.record_scores import RATE_FLOOR
from slate.services.record_scores import Cost
from slate.services.record_scores import OpenRecord
from slate.services.record_scores import StandIn
from slate.services.record_scores import cost_of
from slate.services.record_scores import needs_placing
from slate.services.record_scores import record_note
from slate.services.record_scores import score_of
from slate.services.record_scores import unscored_slots

WEIGHTS = schemas.ScoreWeights(delay_cost_over_cost=1.0, focus=0.5, age=0.1, replace_threshold=1.0)
CREATED = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)


def open_record(number: int, kind: Kind, benefit: float | None, initiative: int | None = None) -> OpenRecord:
    return OpenRecord(number, kind, CREATED, benefit, 'why' if benefit is not None else None, None, None, initiative=initiative)


@pytest.mark.parametrize(
    ('benefit', 'stand_in', 'spent', 'band', 'cost', 'basis', 'note'),
    [
        (2.0, StandIn(2.0, 4.0, 'estimate'), 0.0, 'week', 2.0, 'estimate', 'cost: its estimate less what it spent'),
        (1.0, StandIn(4.0, 8.0, 'estimate'), 0.0, 'month', 4.0, 'estimate', 'cost: its estimate less what it spent'),
        (1.0, StandIn(13.0, 20.0, 'estimate'), 0.0, 'quarter', 13.0, 'estimate', 'cost: its estimate less what it spent'),
        (1.0, StandIn(14.0, 20.0, 'estimate'), 0.0, 'longer', 14.0, 'estimate', 'cost: its estimate less what it spent'),
        (0.0, StandIn(2.0, 4.0, 'estimate'), 0.0, 'no_benefit', 2.0, 'estimate', 'no benefit: why'),
        (1.0, StandIn(3.0, 6.0, 'median_of_open'), 1.0, 'month', 2.0, 'median_of_open', 'cost: the median of open issues stands in'),
        (3.0, None, 50.0, 'week', 1.0, 'no_estimate', 'cost: no estimate, benefit alone orders it'),
        (1.0, StandIn(10.0, 40.0, 'estimate'), 12.0, 'month', 4.0, 'past_median', 'cost: past its median estimate'),
        (1.0, StandIn(0.0, 0.0, 'estimate'), 5.0, 'week', 1e-9, 'past_median', 'cost: past its median estimate'),
    ],
    ids=['week', 'month', 'quarter', 'longer', 'benefit 0', 'median of open', 'no estimate', 'past median', 'past a zero p90'],
)
def test_each_band_and_edge_case_scores_finite_and_names_its_cost(benefit, stand_in, spent, band, cost, basis, note):
    scored = score_of(benefit, cost_of(stand_in, spent), focus_factor=0.5, age_weeks=3.0, weights=WEIGHTS)
    assert (scored.band, scored.cost.basis) == (band, basis)
    assert scored.cost.amount == pytest.approx(cost)
    assert math.isfinite(scored.value)
    assert scored.value == pytest.approx(math.log2(scored.rate) + 0.5 * math.log2(0.5) + 0.1 * math.log2(4.0))
    assert record_note(open_record(1, Kind.ISSUE, benefit), scored) == note


def test_benefit_0_sits_below_every_payback_faster_than_the_floor_and_unscored_has_no_score():
    nothing = score_of(0.0, Cost(1.0, 'estimate'), 1.0, 0.0, WEIGHTS)
    slowest = score_of(1.0, Cost(1 / RATE_FLOOR - 1, 'estimate'), 1.0, 0.0, WEIGHTS)
    assert nothing.rate == RATE_FLOOR
    assert nothing.value < slowest.value
    assert record_note(open_record(1, Kind.IDEA, None), None) == 'unscored: no benefit judged yet'


def test_unscored_slots_are_unjudged_initiatives_ideas_and_issues_in_no_active_initiative():
    records = {
        1: open_record(1, Kind.INITIATIVE, None),
        2: open_record(2, Kind.ISSUE, None, initiative=1),
        3: open_record(3, Kind.ISSUE, None),
        4: open_record(4, Kind.IDEA, None),
        5: open_record(5, Kind.ISSUE, 2.0),
    }
    assert unscored_slots(records) == [1, 3, 4]


@pytest.mark.parametrize(
    ('placed', 'effective', 'moves'),
    [(None, None, False), (None, 2.0, True), (2.0, None, True), (2.0, 3.0, False), (2.0, 3.01, True), (2.0, 0.99, True)],
    ids=['never scored', 'gains a score', 'loses its score', 'at the threshold', 'past it', 'past it downward'],
)
def test_a_slot_moves_only_past_the_replace_threshold_or_when_it_gains_or_loses_a_score(placed, effective, moves):
    assert needs_placing(placed, effective, WEIGHTS.replace_threshold) is moves
