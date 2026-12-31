import datetime as dt
import hashlib
from pathlib import Path

import pytest
from fastapi import status
from sqlalchemy import text

from slate.api.resource_answers import RESOURCE_MEDIA_TYPE
from slate.services import estimates
from tests.api.endpoints.test_upkeep import PERSON
from tests.api.endpoints.test_upkeep import file
from tests.api.endpoints.test_upkeep import finished
from tests.api.endpoints.test_upkeep import ok
from tests.api.endpoints.test_upkeep import opened

WEIGHTS_FILES = Path(__file__).parents[3] / 'cli' / 'internal' / 'cli' / 'testdata' / 'weights'
TOKENS = WEIGHTS_FILES / 'slate-weights.yaml'
HOURS = WEIGHTS_FILES / 'hours.yaml'


def codes(answer: dict) -> tuple[list[str], list[str]]:
    return [effect['code'] for effect in answer['side_effects']], [warning['code'] for warning in answer['warnings']]


def factor_weights(client, number: int) -> dict[str, float]:
    return {factor['name']: factor['weight'] for factor in ok(client.get(f'/records/{number}'))['score']['factors']}


def test_weights_set_from_a_file_rescore_the_queue_and_keep_every_earlier_row(committed_api):
    """A benefit judged in one unit leaves its slot unscored once a weights file moves the unit, until it is judged again."""
    person = committed_api.call_as(PERSON)
    defaults = ok(person.get('/weights'))
    assert (defaults['defaults'], defaults['unit'], defaults['kinds'], defaults['digest']) == (True, 'units', {'units': 1.0}, None)
    retry = file(person, 'Retry the upload when the network drops', repo='sync')
    ok(person.put(f'/records/{retry}/benefit', json={'benefit_per_week': 4.0, 'benefit_reason': 'Uploads stop failing on hotel wifi'}))
    placed = finished(committed_api, opened(committed_api)['upkeep_pass']['id'])['placed']
    assert [(slot['number'], slot['placed_from'], slot['placed_at']) for slot in placed] == [(retry, None, pytest.approx(2.0, abs=0.01))]

    person = committed_api.call_as(PERSON)
    tokens = ok(person.put('/weights', json={'file': TOKENS.read_text()}))
    assert codes(tokens) == ([], ['cost_unit_changed'])
    assert (tokens['weights']['unit'], tokens['weights']['digest']) == (
        'input-token-equivalents',
        hashlib.sha256(TOKENS.read_bytes()).hexdigest(),
    )
    assert tokens['weights']['basis'].startswith("Anthropic's published API prices")
    assert codes(ok(person.put('/weights', json={'file': TOKENS.read_text()}))) == ([], ['weights_unchanged'])
    pending = ok(person.get('/upkeep/pending'))
    assert (pending['waiting'], pending['changes'], pending['rescorings'], pending['unscored']) == (False, 0, 1, 1)
    score = ok(person.get(f'/records/{retry}'))['score']
    assert (score['band'], score['benefit_unit'], score['unit']) == ('unscored', 'units', 'input-token-equivalents')
    listed = next(row for row in ok(person.get('/issues', params={'repo': 'sync'})) if row['number'] == retry)
    assert (listed['benefit_per_week'], listed['benefit_unit'], listed['cost'], listed['cost_unit']) == (
        4.0,
        'units',
        None,
        'input-token-equivalents',
    )

    hours = ok(person.put('/weights', json={'file': HOURS.read_text()}))
    assert codes(hours) == (['weights_replaced'], ['cost_unit_changed'])
    history = ok(person.get('/weights/history'))
    assert [(row['id'], row['unit'], row['defaults']) for row in history] == [
        (hours['weights']['id'], 'hours', False),
        (tokens['weights']['id'], 'input-token-equivalents', False),
    ]
    ok(person.put(f'/records/{retry}/benefit', json={'benefit_per_week': 4.0, 'benefit_reason': 'Uploads stop failing on hotel wifi'}))
    assert factor_weights(person, retry) == {'delay_cost_over_cost': 2.0, 'focus': 0.25, 'age': 0.1}
    assert ok(person.get(f'/records/{retry}'))['score']['placed_score'] == pytest.approx(2.0, abs=0.01)

    placed = finished(committed_api, opened(committed_api)['upkeep_pass']['id'])['placed']
    assert [(slot['number'], slot['placed_at']) for slot in placed] == [(retry, pytest.approx(4.0, abs=0.02))]
    refused = committed_api.call_as(PERSON).put('/weights', json={'file': 'cost:\n  unit: hours\n  kinds: {}\n'})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert 'cost.basis' in refused.json()['message'] and 'cost.kinds' in refused.json()['message']


def message(key: str, written: dt.datetime, uncached_input: int, output: int, cache_read: int = 0) -> dict:
    amounts = {'uncached_input': uncached_input, 'cache_write': 0, 'cache_read': cache_read, 'output': output}
    return {'key': key, 'spent_ts': written.isoformat(), 'model': 'claude-opus-5-5', 'amounts': amounts}


def spend(client, number: int, session: str, uncached_input: int, output: int, cache_read: int = 0) -> None:
    opened = {'record': number, 'opened_by': f'claude-code/{session}', 'session': session, 'step': 'build'}
    name = ok(client.post('/worklogs', json=opened))['worklog']['name']
    started = dt.datetime.fromisoformat(ok(client.get(f'/worklogs/{name}'))['spans'][0]['started_ts'])
    usage = [message(f'{session}-m', started + dt.timedelta(seconds=1), uncached_input, output, cache_read)]
    ok(client.put(f'/sessions/{session}/amounts', json={'moments': usage}))


def test_a_new_record_gets_a_range_estimate_and_keeps_its_first(txn_api_logged_in):
    """Six completed issues cost 150 to 400 input-token equivalents, 50 apart, so the deciles fall halfway between them."""
    client, _ = txn_api_logged_in
    ok(client.put('/weights', json={'file': TOKENS.read_text()}))
    idea = ok(client.post('/ideas', json={'title': 'Resume an upload where it stopped'}))['idea']['number']
    for step in range(1, 7):
        done = file(client, f'Sync step {step}', repo='sync')
        spend(client, done, f'done-{step}', uncached_input=100, output=10 * step)
        ok(client.patch(f'/issues/{done}', json={'status': 'completed'}))

    fresh = file(client, 'Sync the manifest first', repo='sync')
    estimate = ok(client.get(f'/records/{fresh}'))['estimate']
    first = estimate['first']
    assert (estimate['count'], first['first'], first['too_little_history'], first['records_like_it']) == (1, True, False, 6)
    assert (first['unit'], first['cost_p10'], first['cost_p50'], first['cost_p90']) == ('input-token-equivalents', 175.0, 275.0, 375.0)
    assert [(kind['kind'], kind['p50'], kind['records_with_it']) for kind in first['kinds']] == [
        ('cache_read', 0.0, 0),
        ('cache_write', 0.0, 0),
        ('output', 35.0, 6),
        ('uncached_input', 100.0, 6),
    ]

    ok(client.post(f'/ideas/{idea}/promote', json={'kind': 'issue', 'footprint': [{'repo': 'sync'}], 'autofix': False}))
    promoted = ok(client.get(f'/records/{idea}'))['estimate']
    assert (promoted['count'], promoted['first']['record_kind'], promoted['first']['too_little_history']) == (2, 'idea', True)
    assert (promoted['latest']['record_kind'], promoted['latest']['cost_p50']) == ('issue', 275.0)

    spend(client, fresh, 'fresh', uncached_input=300, output=0)
    judgment = {'benefit_per_week': 10.0, 'benefit_reason': 'Every sync after it starts clean'}
    judged = ok(client.put(f'/records/{fresh}/benefit', json=judgment, headers={'Accept': RESOURCE_MEDIA_TYPE}))['resource']['status']
    assert (judged['benefit_per_week'], judged['cost_basis'], judged['cost'], judged['effective_band']) == (
        10.0,
        'past_median',
        37.5,
        'month',
    )
    score = ok(client.get(f'/records/{fresh}'))['score']
    assert (score['cost_basis'], score['cost'], score['band']) == ('past_median', 37.5, 'month')
    assert fresh in [row['number'] for row in ok(client.get('/queue'))['queue']]


def test_each_step_opened_on_an_initiative_writes_a_marked_estimate_and_from_preflight_on_sums_its_root_issues(txn_api_logged_in):
    """Six rounds spent 1500 to 4000 in their own steps, and each sync issue estimates 175, 275 and 375.

    So from preflight on, the own steps' 1750, 2750 and 3750 plus two root issues read 2100, 3300 and 4500.
    A second hold at design adds nothing. The child sits under a summed parent, and the decision spends nothing of its own.
    The retro's estimate reads the same after both root issues spend 5000, because no step estimate draws on the initiative's own work.
    """
    client, _ = txn_api_logged_in
    ok(client.put('/weights', json={'file': TOKENS.read_text()}))
    for step in range(1, 7):
        done = file(client, f'Sync step {step}', repo='sync')
        spend(client, done, f'done-{step}', uncached_input=100, output=10 * step)
        ok(client.patch(f'/issues/{done}', json={'status': 'completed'}))
    rounds = []
    for step in range(1, 7):
        rounds.append(
            ok(client.post('/initiatives', json={'name': f'Sync round {step}', 'summary': 'A sync round.'}))['initiative']['number']
        )
        spend(client, rounds[-1], f'round-{step}', uncached_input=1000, output=100 * step)
        ok(client.patch(f'/initiatives/{rounds[-1]}', json={'status': 'completed'}))
    plan = ok(client.post('/initiatives', json={'name': 'Resumable sync', 'summary': 'A sync resumes.'}))['initiative']['number']
    parent = file(client, 'Resume a sync', repo='sync', initiative=plan)
    crash = file(client, 'Resume a sync after a crash', repo='sync', initiative=plan, parent=parent)
    metered = file(client, 'Resume a sync over a metered link', repo='sync', initiative=plan)
    file(client, 'Decide where a resumed sync keeps its offset', repo='sync', initiative=plan, type='decision')

    holder = 'claude-code/s1'
    ok(client.post('/claims', json={'record': plan, 'holder': holder, 'step': 'design'}))
    ok(client.post(f'/claims/{plan}/release', json={'released_by': holder}))
    ok(client.post('/claims', json={'record': plan, 'holder': holder, 'step': 'design'}))
    for moved_to in ('preflight', 'design', 'preflight'):
        ok(client.post(f'/claims/{plan}/advance', json={'holder': holder, 'step': moved_to}))

    estimate = ok(client.get(f'/records/{plan}'))['estimate']
    series = estimate['series']
    assert [(each['step'], each['summed_issues']) for each in series] == [
        (None, None),
        ('design', None),
        ('preflight', [parent, metered]),
        ('design', None),
        ('preflight', [parent, metered]),
    ]
    assert (estimate['count'], estimate['first'], estimate['latest']) == (5, series[0], series[-1])
    summed = series[-1]
    assert (summed['cost_p10'], summed['cost_p50'], summed['cost_p90'], sorted(summed['like_numbers'])) == (2100.0, 3300.0, 4500.0, rounds)
    assert [(kind['kind'], kind['p50'], kind['records_with_it']) for kind in summed['kinds']] == [
        ('cache_read', 0.0, 0),
        ('cache_write', 0.0, 0),
        ('output', 420.0, 6),
        ('uncached_input', 1200.0, 6),
    ]
    assert series[1]['cost_p50'] == 2750.0

    ok(client.patch(f'/issues/{crash}', json={'status': 'completed'}))
    for built in (parent, metered):
        spend(client, built, f'built-{built}', uncached_input=5000, output=0)
        ok(client.patch(f'/issues/{built}', json={'status': 'completed'}))
    ok(client.post(f'/claims/{plan}/advance', json={'holder': holder, 'step': 'retro'}))
    retro = ok(client.get(f'/records/{plan}'))['estimate']['latest']
    assert (retro['step'], retro['cost_p10'], retro['cost_p50'], retro['cost_p90']) == ('retro', 2100.0, 3300.0, 4500.0)
    assert metered not in ok(client.get(f'/records/{parent}'))['estimate']['latest']['like_numbers']


def test_an_initiative_costs_its_roots_a_child_takes_its_parents_score_and_an_unestimated_idea_takes_every_records_median(
    txn_api_logged_in,
):
    """An initiative holds a parent and its child, a parent outside it waits on its child, and an idea has no promoted history."""
    client, _ = txn_api_logged_in
    ok(client.put('/weights', json={'file': TOKENS.read_text()}))
    for step in range(1, 7):
        done = file(client, f'Sync step {step}', repo='sync')
        spend(client, done, f'done-{step}', uncached_input=100, output=10 * step)
        ok(client.patch(f'/issues/{done}', json={'status': 'completed'}))
    plan = ok(client.post('/initiatives', json={'name': 'Resumable sync', 'summary': 'A sync resumes.'}))['initiative']['number']
    parent = file(client, 'Resume a sync', repo='sync', initiative=plan)
    child = file(client, 'Resume a sync after a crash', repo='sync', initiative=plan, parent=parent)
    outside = file(client, 'Show sync progress', repo='sync')
    under_it = file(client, 'Show sync progress per file', repo='sync', parent=outside)
    idea = ok(client.post('/ideas', json={'title': 'Sync over a metered link'}))['idea']['number']
    for number in (plan, outside, idea):
        ok(client.put(f'/records/{number}/benefit', json={'benefit_per_week': 1000.0, 'benefit_reason': 'Every sync gets faster'}))
    spend(client, child, 'child', uncached_input=80, output=0)

    initiative = ok(client.get(f'/records/{plan}'))['score']
    assert (initiative['cost'], initiative['cost_basis']) == (195.0, 'estimate')
    outside_score = ok(client.get(f'/records/{outside}'))['score']
    waiting_child = ok(client.get(f'/records/{under_it}'))['score']
    assert (waiting_child['effective_score'], waiting_child['inherited_from']) == (pytest.approx(outside_score['score'], abs=1e-6), outside)
    assert ok(client.get(f'/records/{outside}'))['score']['inherited_from'] is None
    unestimated = ok(client.get(f'/records/{idea}'))['score']
    assert (unestimated['cost'], unestimated['cost_basis']) == (275.0, 'median_of_all_open')

    def own_benefit_and_cost(row: dict) -> tuple:
        return row['benefit_per_week'], row['benefit_unit'], row['cost'], row['cost_basis'], row['cost_unit']

    tokens = 'input-token-equivalents'
    issues = {row['number']: row for row in ok(client.get('/issues', params={'repo': 'sync'}))}
    assert own_benefit_and_cost(issues[outside]) == (1000.0, tokens, outside_score['cost'], outside_score['cost_basis'], tokens)
    assert own_benefit_and_cost(issues[under_it]) == (None, None, None, None, tokens)
    ideas = {row['number']: row for row in ok(client.get('/ideas'))}
    assert own_benefit_and_cost(ideas[idea]) == (1000.0, tokens, 275.0, 'median_of_all_open', tokens)


def test_an_idea_draws_its_estimate_from_completed_work_of_its_judged_size(txn_api_logged_in, monkeypatch):
    """Five completed free issues cost 150 to 350, and five initiatives of two issues 1000 to 1400.

    Five of five issues cost 9000 to 9400, and five ideas promoted to initiatives 5000 to 5400. The
    five nearest stand behind each estimate. So an idea not yet sized keeps drawing from the
    promoted ones. One sized at one issue reads the free issues, at two the small initiatives, and
    at five the large ones. An edited description leaves the size pricing it, marked not current.
    """
    monkeypatch.setattr(estimates, 'NEAREST', 5)
    client, _ = txn_api_logged_in
    ok(client.put('/weights', json={'file': TOKENS.read_text()}))
    free = []
    for step in range(1, 6):
        free.append(file(client, f'Sync step {step}', repo='sync'))
        spend(client, free[-1], f'free-{step}', uncached_input=100, output=10 * step)
        ok(client.patch(f'/issues/{free[-1]}', json={'status': 'completed'}))

    def completed_initiative(name: str, issues: int, cost: int) -> int:
        number = ok(client.post('/initiatives', json={'name': name, 'summary': 'A sync round.'}))['initiative']['number']
        for part in range(issues):
            ok(client.patch(f'/issues/{file(client, f"{name} part {part}", repo="sync", initiative=number)}', json={'status': 'completed'}))
        spend(client, number, f'{name}-steps', uncached_input=cost, output=0)
        ok(client.patch(f'/initiatives/{number}', json={'status': 'completed'}))
        return number

    small = [completed_initiative(f'Small round {step}', 2, 900 + 100 * step) for step in range(1, 6)]
    large = [completed_initiative(f'Large round {step}', 5, 8900 + 100 * step) for step in range(1, 6)]
    promoted = []
    for step in range(1, 6):
        promoted.append(ok(client.post('/ideas', json={'title': f'Sync idea {step}'}))['idea']['number'])
        ok(client.post(f'/ideas/{promoted[-1]}/promote', json={'summary': 'A promoted sync idea.'}))
        spend(client, promoted[-1], f'promoted-{step}', uncached_input=4900 + 100 * step, output=0)
        ok(client.patch(f'/initiatives/{promoted[-1]}', json={'status': 'completed'}))

    def drawn(idea: int) -> tuple[float, list[int]]:
        latest = ok(client.get(f'/records/{idea}'))['estimate']['latest']
        return latest['cost_p50'], sorted(latest['like_numbers'])

    unsized = ok(client.post('/ideas', json={'title': 'Resume a sync', 'description': 'Keep the offset.'}))['idea']['number']
    assert drawn(unsized) == (5200.0, promoted)
    for issues, like, p50 in ((1, free, 250.0), (2, small, 1200.0), (5, large, 9200.0)):
        idea = ok(client.post('/ideas', json={'title': f'Resume a sync in {issues}', 'description': 'Keep the offset.'}))['idea']['number']
        reason = f'{issues} sessions of change'
        written = ok(client.put(f'/ideas/{idea}/size', json={'issues': issues, 'reason': reason}))['idea']['size']
        assert (written, drawn(idea)) == ({'issues': issues, 'reason': reason, 'current': True}, (p50, sorted(like)))
    ok(client.patch(f'/ideas/{idea}', json={'description': 'Keep the offset and the checksum.'}))
    assert (ok(client.get(f'/ideas/{idea}'))['size']['current'], drawn(idea)) == (False, (9200.0, sorted(large)))
    assert ok(client.get(f'/records/{unsized}'))['estimate']['count'] == 1


def test_an_upkeep_finish_writes_the_first_estimate_of_each_open_record_that_holds_none(committed_api):
    """Records created before the estimate listener hold none. A completed one stays without."""
    person = committed_api.call_as(PERSON)
    ok(person.put('/weights', json={'file': TOKENS.read_text()}))
    for step in range(1, 7):
        done = file(person, f'Sync step {step}', repo='sync')
        spend(person, done, f'done-{step}', uncached_input=100, output=10 * step)
        ok(person.patch(f'/issues/{done}', json={'status': 'completed'}))
    plan = ok(person.post('/initiatives', json={'name': 'Resumable sync', 'summary': 'A sync resumes.'}))['initiative']['number']
    crash = file(person, 'Resume a sync after a crash', repo='sync', initiative=plan)
    reboot = file(person, 'Resume a sync after a reboot', repo='sync', initiative=plan)
    ok(person.put(f'/records/{plan}/benefit', json={'benefit_per_week': 1000.0, 'benefit_reason': 'Every sync gets faster'}))
    with committed_api.superuser.begin() as connection:
        connection.execute(
            text('DELETE FROM record_estimates WHERE record_number = ANY(:numbers)'), {'numbers': [plan, crash, reboot, done]}
        )
    assert ok(person.get(f'/records/{plan}'))['score']['cost_basis'] == 'no_estimate'

    lines = finished(committed_api, opened(committed_api)['upkeep_pass']['id'])['lines']
    assert {'label': 'estimated', 'text': '3 open records gained a missing estimate'} in lines
    person = committed_api.call_as(PERSON)
    assert ok(person.get(f'/records/{plan}'))['score']['cost_basis'] == 'estimate'
    assert [ok(person.get(f'/records/{number}'))['estimate']['first']['first'] for number in (crash, reboot)] == [True, True]
    assert ok(person.get(f'/records/{done}'))['estimate'] is None


def described(length: int) -> str:
    """A description `length` characters long that lands through a pull request with one review round."""
    lands = '\n\nLands: a pull request with one review round'
    return 'Resume the sync ' + 'x' * (length - len(lands) - 16) + lands


def spend_compacting(client, number: int, session: str, compactions: int) -> list[str]:
    """One session on the issue: a turn, then each compaction's request carrying one `compactions`. Answers the report's warnings."""
    opened = {'record': number, 'opened_by': f'claude-code/{session}', 'session': session, 'step': 'build'}
    name = ok(client.post('/worklogs', json=opened))['worklog']['name']
    started = dt.datetime.fromisoformat(ok(client.get(f'/worklogs/{name}'))['spans'][0]['started_ts'])
    moments = [message(f'{session}-turn', started + dt.timedelta(seconds=1), 100, 10, 1_000_000)]
    for each in range(compactions):
        compacted = message(f'{session}-compact-{each}', started + dt.timedelta(seconds=2 + each), 100_000, 10_000, 300_000)
        compacted['amounts']['compactions'] = 1
        moments.append(compacted)
    return codes(ok(client.put(f'/sessions/{session}/amounts', json={'moments': moments})))[1]


def test_fits_one_session_prices_the_whole_issue_against_its_halves(txn_api_logged_in, monkeypatch):
    """Six completed issues like the issue compacted four times in their largest session, and six like each half once.

    The five nearest stand behind each estimate, so the whole draws four compactions and each half
    one. A whole then prices a start, four compactions and a round, and its halves two of each but
    two compactions. So the whole is cheaper exactly while a round and a start cost more than two
    compactions. Each push moves only the round's rate, and the condition reads alike from the
    issue's read, the issue list and the list across kinds.
    """
    monkeypatch.setattr(estimates, 'NEAREST', 5)
    client, _ = txn_api_logged_in
    ok(client.put('/weights', json={'file': TOKENS.read_text()}))
    warned: list[str] = []
    for like, (length, paths, compactions) in enumerate([(4000, 8, 4)] * 6 + [(2000, 4, 1)] * 6):
        done = file(
            client, f'Sync part {like}', repo='sync', paths=[f'sync/part_{path}.py' for path in range(paths)], description=described(length)
        )
        warned += spend_compacting(client, done, f'done-{like}', compactions)
        ok(client.patch(f'/issues/{done}', json={'status': 'completed'}))
    issue = file(client, 'Resume a sync', repo='sync', paths=[f'sync/resume_{path}.py' for path in range(8)], description=described(4000))
    latest = ok(client.get(f'/records/{issue}'))['estimate']['latest']
    counted = next(kind for kind in latest['kinds'] if kind['kind'] == 'compactions')
    assert (counted['session_p50'], latest['compactions_session_p50_of_halves']) == (4.0, [1.0, 1.0])

    def fits() -> tuple[str, str]:
        resource = {'Accept': RESOURCE_MEDIA_TYPE}
        name = f'slate/records/{issue}'
        by_id = ok(client.get(f'/issues/{issue}', headers=resource))['status']
        listed = next(item['status'] for item in ok(client.get('/issues', headers=resource))['items'] if item['name'] == name)
        across = next(item['status'] for item in ok(client.get('/records?limit=1000', headers=resource))['items'] if item['name'] == name)
        each = [
            next(condition for condition in status['conditions'] if condition['type'] == 'FitsOneSession')
            for status in (by_id, listed, across)
        ]
        assert each[1:] == each[:1] * 2, each
        return each[0]['status'], each[0]['reason']

    def push(round_cache_read: int, count: int, replace: bool = False) -> list[str]:
        window = {'window_start_ts': '2026-11-30T00:00:00Z', 'window_end_ts': '2026-12-30T00:00:00Z', 'count': count}
        rates = [
            {'event': 'session_start', **window, 'p50': {'cache_read': 100_000}, 'p90': {'cache_read': 400_000}},
            {'event': 'compaction', **window, 'p50': {'cache_read': 1_000_000}, 'p90': {'cache_read': 4_000_000}},
            {'event': 'review_round', **window, 'p50': {'cache_read': round_cache_read}, 'p90': {'cache_read': round_cache_read * 3}},
        ]
        return codes(ok(client.put('/cost-rates', json={'rates': rates, 'replace': replace})))[1]

    assert fits() == ('Unknown', 'NoCostRates')
    assert push(round_cache_read=3_000_000, count=1000) == []
    assert fits() == ('True', 'WholePricesBelowSplit')
    assert push(round_cache_read=1_000_000, count=1000) == []
    assert fits() == ('False', 'SplitPricesBelowWhole')
    assert push(round_cache_read=3_000_000, count=400) == ['cost_rate_kept'] * 3
    assert fits() == ('False', 'SplitPricesBelowWhole')
    assert [rate['count'] for rate in ok(client.get('/cost-rates'))['rates']] == [1000] * 3
    assert push(round_cache_read=3_000_000, count=400, replace=True) == []
    assert fits() == ('True', 'WholePricesBelowSplit')
    assert 'kinds_undeclared' not in warned
