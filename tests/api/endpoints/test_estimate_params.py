import datetime as dt

from sqlalchemy import text

from tests.api.endpoints.test_upkeep import PERSON
from tests.api.endpoints.test_upkeep import file
from tests.api.endpoints.test_upkeep import finished
from tests.api.endpoints.test_upkeep import ok
from tests.api.endpoints.test_upkeep import opened
from tests.api.endpoints.test_weights import TOKENS
from tests.api.endpoints.test_weights import spend

REPOS = ('web', 'docs', 'sync', 'search')
LANDINGS = ('main', 'a pull request')


def described(lands: str) -> str:
    """A description of one length whatever it lands by, so the landing alone tells two apart."""
    line = f'\n\nLands: {lands}'
    return 'Resume the sync ' + 'x' * (400 - len(line) - 16) + line


def test_a_fit_weighs_the_repo_that_predicts_cost_above_the_landing_and_a_finish_fits_again_a_week_on(committed_api):
    """Each repo's issues cost ten times the last repo's, whatever they land by, and a little more each.

    Each repo holds three of the 24 issues landing each way. So an issue's same-landing neighbors in
    the other three repos outnumber those in its own three to one. The five nearest stay in its repo
    only where a repo weighs more than a landing. The 19 issues with five closed before them are the
    targets. An estimate drawn after the fit names its set. A finish fits again once the newest set
    is eight days old, and not while it is a day old.
    """
    person = committed_api.call_as(PERSON)
    ok(person.put('/weights', json={'file': TOKENS.read_text()}))
    for each in range(24):
        repo = each % 4
        done = file(person, f'Sync part {each}', repo=REPOS[repo], description=described(LANDINGS[each // 4 % 2]))
        spend(person, done, f'done-{each}', uncached_input=2_000 * 10**repo + 100 * each, output=0)
        ok(person.patch(f'/issues/{done}', json={'status': 'completed'}))

    fitted = ok(person.post('/estimate-params/fit'))
    new, previous = fitted['estimate_params'], fitted['previous']
    assert (previous['fitted'], new['fitted'], new['targets'], new['previous_params_id']) == (False, True, 19, None)
    assert new['other_repo'] > new['other_landing'], new
    assert new['error'] < new['previous_error'], new
    assert [effect['code'] for effect in fitted['side_effects']] == ['estimate_params_fitted']
    fresh = file(person, 'Resume the sync after a crash', repo='sync', description=described('main'))
    assert ok(person.get(f'/records/{fresh}'))['estimate']['latest']['params_id'] == new['id']

    def sets_after_a_finish_with_the_newest_aged(age: dt.timedelta) -> int:
        with committed_api.superuser.begin() as connection:
            connection.execute(text('UPDATE estimate_params SET fitted_ts = now() - :age'), {'age': age})
        finished(committed_api, opened(committed_api)['upkeep_pass']['id'])
        return len(ok(committed_api.call_as(PERSON).get('/estimate-params/history')))

    assert sets_after_a_finish_with_the_newest_aged(dt.timedelta(days=8)) == 2
    assert sets_after_a_finish_with_the_newest_aged(dt.timedelta(days=1)) == 2
