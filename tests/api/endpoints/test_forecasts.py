"""Each lane's forecast, each step's history, and an issue's depth, over records seeded into whole past weeks."""

import datetime as dt

import pytest
from fastapi import status
from sqlalchemy import update

from slate import models
from slate.models.worklog import WORKLOG_FINISHED
from tests.util import show_status_and_response


@pytest.fixture
def client_and_session(txn_api_logged_in):
    return txn_api_logged_in


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def this_monday() -> dt.datetime:
    today = dt.datetime.now(dt.UTC).date()
    return dt.datetime.combine(today - dt.timedelta(days=today.weekday()), dt.time(), dt.UTC)


def spend(client, number: int, units: float, step: str = 'build') -> None:
    """Open a worklog on the record under a session of its own, and report that session's cost there."""
    session = f's{number}-{step}'
    ok(client.post('/worklogs', json={'record': number, 'opened_by': f'claude-code/{session}', 'session': session, 'step': step}), 201)
    moment = {'key': f'm-{session}', 'spent_ts': dt.datetime.now(dt.UTC).isoformat(), 'amounts': {'units': units}}
    ok(client.put(f'/sessions/{session}/amounts', json={'moments': [moment]}))


def file_issue(client, title: str, initiative: int | None = None) -> int:
    body = {'title': title, 'autofix': False} if initiative is None else {'title': title, 'initiative': initiative}
    return ok(client.post('/issues', json=body), status.HTTP_201_CREATED)['issue']['number']


def backdate(session, number: int, created: dt.datetime, closed: dt.datetime | None = None) -> None:
    values = {'created_ts': created} if closed is None else {'created_ts': created, 'closed_ts': closed}
    session.execute(update(models.Issue).where(models.Issue.number == number).values(**values))


def test_a_lane_whose_arrivals_outrun_its_closes_forecasts_no_finish(client_and_session):
    """Each of four whole weeks, the free lane closes 20 and files 30, so it never finishes.

    The initiative lane files and closes 20 a week inside initiatives already in the lane, so none of it arrives. Its design,
    ended in the second week, closes 8 more there. Its one slot, 10 left, finishes in a week.
    """
    client, session = client_and_session
    monday = this_monday()
    weeks = [monday - dt.timedelta(weeks=back) + dt.timedelta(days=2) for back in (4, 3, 2, 1)]
    plan = ok(client.post('/initiatives', json={'summary': 'It is done.', 'name': 'Forecast'}), status.HTTP_201_CREATED)['initiative'][
        'number'
    ]
    done = ok(client.post('/initiatives', json={'summary': 'It is done.', 'name': 'Finished'}), status.HTTP_201_CREATED)['initiative'][
        'number'
    ]
    closed = []
    for week in weeks:
        for lane, initiative in (('free', None), ('free', None), ('initiative', plan), ('initiative', done)):
            number = file_issue(client, f'{lane} closed in {week:%d %b}', initiative)
            spend(client, number, 10)
            ok(client.patch(f'/issues/{number}', json={'status': 'completed'}))
            closed.append((number, lane, week))
    still_open = [(file_issue(client, f'free open from {week:%d %b}'), week) for week in weeks]
    left = file_issue(client, 'still to build', plan)
    spend(client, plan, 8, step='design')
    ok(client.patch(f'/initiatives/{done}', json={'status': 'completed'}))

    for number, _, week in closed:
        backdate(session, number, week, week)
    for number, week in still_open:
        backdate(session, number, week)
    backdate(session, left, weeks[0])
    session.execute(update(models.Initiative).where(models.Initiative.number == done).values(closed_ts=weeks[-1]))
    session.execute(
        update(models.Worklog)
        .where(models.Worklog.record_number.in_([number for number, lane, _ in closed if lane == 'initiative']))
        .values(started_ts=weeks[0])
    )
    session.execute(
        update(models.Worklog)
        .where(models.Worklog.record_number == plan)
        .values(started_ts=weeks[1], ended_ts=weeks[1], outcome=WORKLOG_FINISHED)
    )
    session.flush()

    free = ok(client.get('/forecasts', params={'lane': 'free'}))['lanes']
    assert [lane['lane'] for lane in free] == ['free']
    free = free[0]
    assert (free['weeks_of_closes'], free['closed_per_week'], free['arriving_per_week']) == (4, 20, 30)
    assert free['no_finish'] and not free['too_little_history']
    assert free['note'] == 'no finish while arrivals outrun closes: 30 arriving a week, 20 closed'
    assert [slot['number'] for slot in free['slots']] == sorted(number for number, _ in still_open)
    assert all((slot['p50_date'], slot['undated']) == (None, 'no_finish') for slot in free['slots'])

    read = ok(client.get('/forecasts', params={'by': 'initiative'}))
    initiative = read['lanes'][0]
    assert (initiative['lane'], initiative['closed_per_week'], initiative['arriving_per_week']) == ('initiative', 22, 0)
    [slot] = initiative['slots']
    assert (slot['number'], slot['cost_left'], slot['p50_weeks'], slot['p85_weeks']) == (plan, 10, 1, 1)
    groups = {group['number']: group for group in read['groups']}
    assert [week['closed'] for week in groups[plan]['closed_by_week']][-4:] == [10, 18, 10, 10]
    assert groups[plan]['p50_date'] == slot['p50_date']
    assert groups[done]['days_to_complete'] == (weeks[-1] - weeks[0]).days
    assert groups[None]['slots'] == [slot['number'] for slot in read['lanes'][1]['slots']]
    assert (groups[None]['p50_date'], groups[None]['undated']) == (None, 'no_finish')


def test_a_step_with_too_little_history_prints_that_the_rule_decides(client_and_session):
    """Two other initiatives recorded design's catch. Nobody recorded shape's.

    A person then folds one of them into the initiative asked about, and its design outcome adds to that one's.
    """
    client, _ = client_and_session
    numbers = [
        ok(client.post('/initiatives', json={'summary': 'It is done.', 'name': name}), status.HTTP_201_CREATED)['initiative']['number']
        for name in ('Asked', 'Earlier', 'Earlier still')
    ]
    asked, *earlier = numbers
    for number in earlier:
        spend(client, number, 100, step='design')
        ok(client.put(f'/initiatives/{number}/steps/design/outcome', json={'accepted': 1, 'changed': 1, 'rejected': 9}))
    written = ok(client.put(f'/initiatives/{asked}/steps/design/outcome', json={'accepted': 3, 'changed': 0, 'rejected': 1}))
    assert written['outcome']['caught'] == 3
    again = ok(client.put(f'/initiatives/{asked}/steps/design/outcome', json={'accepted': 4, 'changed': 2, 'rejected': 0}))
    assert (again['outcome']['caught'], again['outcome']['rejected']) == (6, 0)
    refused = client.put(f'/initiatives/{asked}/steps/build/outcome', json={'accepted': 1, 'changed': 0, 'rejected': 0})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    read = ok(client.get(f'/initiatives/{asked}/steps'))
    assert (read['rule'], read['rule_decides']) == ({'statement': None}, True)
    steps = {step['step']: step for step in read['steps']}
    assert list(steps) == ['shape', 'design', 'preflight', 'retro']
    assert steps['shape']['note'] == 'no catch recorded: the rule decides'
    assert steps['design']['note'] == 'too little history: 2 design outcomes like it, so the rule decides'
    history = steps['design']['history']
    assert (history['outcomes'], history['caught'], history['rejected']) == (2, 4, 18)
    assert steps['design']['outcome']['caught'] == 6

    ok(client.post(f'/initiatives/{earlier[1]}/fold', json={'into': asked}))
    merged = ok(client.get(f'/initiatives/{asked}/steps'))['steps'][1]
    assert (merged['outcome']['caught'], merged['outcome']['rejected'], merged['history']['outcomes']) == (8, 9, 1)


def test_a_step_with_history_counts_its_points_kept_and_rejected(client_and_session):
    """Five other initiatives recorded preflight's outcome, and no worklog of theirs reported a cost."""
    client, _ = client_and_session
    numbers = [
        ok(client.post('/initiatives', json={'summary': 'It is done.', 'name': f'Reviewed {i}'}), status.HTTP_201_CREATED)['initiative'][
            'number'
        ]
        for i in range(6)
    ]
    asked, *earlier = numbers
    for number, rejected in zip(earlier, (0, 0, 1, 2, 0), strict=True):
        ok(client.put(f'/initiatives/{number}/steps/preflight/outcome', json={'accepted': 14, 'changed': 7, 'rejected': rejected}))
    steps = {step['step']: step for step in ok(client.get(f'/initiatives/{asked}/steps'))['steps']}
    assert steps['preflight']['note'] == (
        'on 5 initiatives like it, its review gave 21 points each that were kept, and 3 of 108 were rejected; the rule decides'
    )


def test_an_issue_takes_its_depth_from_the_documents_it_holds(client_and_session):
    client, _ = client_and_session
    designed, planned, plain = (file_issue(client, title) for title in ('Designed', 'Planned', 'Taken in one shot'))
    ok(client.put(f'/documents/{designed}/design', json={'kind': 'design', 'body': 'How.'}), status.HTTP_201_CREATED)
    ok(client.put(f'/documents/{designed}/plan', json={'kind': 'plan', 'body': 'Steps.'}), status.HTTP_201_CREATED)
    ok(client.put(f'/documents/{planned}/plan', json={'kind': 'plan', 'body': 'Steps.'}), status.HTTP_201_CREATED)
    depths = {number: ok(client.get(f'/issues/{number}/steps')) for number in (designed, planned, plain)}
    assert [depths[number]['depth'] for number in (designed, planned, plain)] == ['design', 'plan', 'one_shot']
    assert depths[designed]['documents'] == ['design', 'plan']
    assert depths[plain]['recommendation'] is None
