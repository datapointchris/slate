import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from fastapi import status

from slate import schemas
from tests.conftest import TEST_PERSON
from tests.session_database import insert_test_data_transactional
from tests.util import place_scores
from tests.util import show_status_and_response

from .crud_test import ApiCrudTester

ISSUES = '/issues'

NEW_ISSUE = schemas.IssueCreate.model_validate(
    {'title': 'Write the issues CLI', 'footprint': [{'repo': 'webapp'}], 'type': 'feature', 'autofix': False}
)


@pytest.fixture
def seeded(txn_api_logged_in):
    client, session = txn_api_logged_in
    insert_test_data_transactional(session, 'issues', 'issue_labels', 'issue_initiatives')
    return client, session


@pytest.fixture
def client(seeded):
    return seeded[0]


def ok(response, code=status.HTTP_200_OK):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()


def wrote(response, code=status.HTTP_200_OK):
    """The issue a write answers with, beside its side effects and warnings."""
    return ok(response, code)['issue']


def refused(response, code):
    assert response.status_code == code, show_status_and_response(response)
    return response.json()['message']


def titles(rows) -> list[str]:
    return [row['title'] for row in rows]


def issue(client, title: str) -> dict:
    return next(row for row in ok(client.get(ISSUES, params={'status': 'all'})) if row['title'] == title)


def create(client, **fields) -> dict:
    return wrote(client.post(ISSUES, json={'autofix': False, 'title': 'Created in a test', **fields}), status.HTTP_201_CREATED)


def ready(client, **params) -> list[dict]:
    """The issues ready to build, in the order `slate next --step build` reads them."""
    return [row['record'] for row in ok(client.get('/queue', params={'step': 'build', **params}))['queue']]


def patch(client, ref, **fields):
    return client.patch(f'{ISSUES}/{ref}', json=fields)


def test_lifecycle(client):
    tester = ApiCrudTester(
        endpoint=ISSUES, new_obj=NEW_ISSUE, written='issue', verify_attr='title', expected_length=6, list_params={'status': 'all'}
    )
    tester.test_lifecycle(client)


class TestReferences:
    def test_an_issue_answers_to_its_number(self, client):
        bug = issue(client, 'Ready bug with high priority')
        assert ok(client.get(f'{ISSUES}/{bug["number"]}'))['id'] == bug['id']

    def test_a_word_is_neither_a_uuid_nor_a_number(self, client):
        refused(client.get(f'{ISSUES}/tomorrow'), status.HTTP_422_UNPROCESSABLE_CONTENT)


class TestCreate:
    def test_a_new_issue_ranks_last(self, client):
        created = create(client)
        assert created['rank'] > max(row['rank'] for row in ok(client.get(ISSUES, params={'status': 'all'})) if row['id'] != created['id'])

    def test_a_new_issue_starts_open_or_incoming(self, client):
        assert create(client, status='incoming')['status'] == 'incoming'
        detail = refused(client.post(ISSUES, json={'autofix': False, 'title': 'Done already', 'status': 'completed'}), 422)
        assert 'incoming or open' in detail

    def test_an_unknown_type_names_the_known_ones(self, client):
        detail = refused(client.post(ISSUES, json={'autofix': False, 'title': 'x', 'type': 'epic'}), 422)
        assert 'decision' in detail

    def test_an_unknown_label_is_refused_rather_than_created(self, client):
        detail = refused(client.post(ISSUES, json={'autofix': False, 'title': 'x', 'labels': ['area-db']}), 422)
        assert 'area-db' in detail
        assert 'area-api' in detail

    def test_two_labels_from_one_group_are_refused(self, client):
        detail = refused(client.post(ISSUES, json={'autofix': False, 'title': 'x', 'labels': ['area-api', 'area-cli']}), 422)
        assert 'area' in detail

    def test_labels_from_different_groups_are_kept(self, client):
        assert create(client, labels=['needs-design', 'area-api'])['labels'] == ['area-api', 'needs-design']

    def test_a_dependency_given_at_create_blocks_the_new_issue(self, client):
        bug = issue(client, 'Ready bug with high priority')
        created = create(client, depends_on=[bug['number']])
        assert created['is_blocked'] is True
        assert created['is_ready'] is False
        assert [row['number'] for row in issue(client, bug['title'])['blocks']] == [created['number']]

    def test_depending_on_its_own_parent_is_refused(self, client):
        """The parent waits on its open child and the child on the parent, so neither would ever enter the ready queue."""
        parent = issue(client, 'Ready task without priority')
        detail = refused(
            client.post(ISSUES, json={'autofix': False, 'title': 'x', 'parent': parent['number'], 'depends_on': [parent['number']]}), 409
        )
        assert f'#{parent["number"]}' in detail

    def test_a_finished_initiative_takes_no_new_work(self, client):
        detail = refused(client.post(ISSUES, json={'autofix': False, 'title': 'x', 'initiative': 'Finished migration'}), 409)
        assert 'completed' in detail

    def test_paths_are_kept_as_prefixes_on_a_repo_and_a_wildcard_is_refused(self, client):
        created = create(client, footprint=[{'repo': 'webapp', 'paths': ['./src/api/', 'src//api', 'docs']}])
        assert created['footprint'][0]['paths'] == ['docs', 'src/api']
        refused(client.post(ISSUES, json={'autofix': False, 'title': 'x', 'footprint': [{'repo': 'webapp', 'paths': ['src/*.py']}]}), 422)

    def test_a_title_reading_like_an_open_issue_files_and_names_it(self, client):
        bug = issue(client, 'Ready bug with high priority')
        answer = ok(
            client.post(
                ISSUES, json={'autofix': False, 'title': 'The ready bug at high priority returns', 'footprint': [{'repo': 'webapp'}]}
            ),
            201,
        )
        assert answer['warnings'][0]['code'] == 'possible_duplicate'
        assert answer['warnings'][0]['record'] == bug['number']

        elsewhere = ok(
            client.post(
                ISSUES, json={'autofix': False, 'title': 'The ready bug at high priority returns', 'footprint': [{'repo': 'mobile'}]}
            ),
            201,
        )
        assert bug['number'] not in [warning['record'] for warning in elsewhere['warnings']]

    def test_an_issue_is_not_named_a_duplicate_of_the_initiative_it_is_filed_under(self, client):
        initiative = next(row for row in ok(client.get('/initiatives')) if row['name'] == 'Ship the issue tracker')

        def warned(**fields) -> list[int]:
            answer = ok(client.post(ISSUES, json={'autofix': False, 'title': 'Ship the issue tracker', **fields}), 201)
            return [warning['record'] for warning in answer['warnings'] if warning['code'] == 'possible_duplicate']

        assert initiative['number'] not in warned(initiative=initiative['number'])
        assert initiative['number'] in warned()


class TestList:
    def test_closed_issues_are_left_out_unless_asked_for(self, client):
        assert 'Completed feature' not in titles(ok(client.get(ISSUES)))
        assert 'Completed feature' in titles(ok(client.get(ISSUES, params={'status': 'all'})))
        assert titles(ok(client.get(ISSUES, params={'status': 'completed'}))) == ['Completed feature']

    def test_an_unknown_status_is_a_422(self, client):
        refused(client.get(ISSUES, params={'status': 'done'}), 422)

    def test_order_is_placed_score_then_age_with_the_unscored_last(self, seeded):
        client, session = seeded
        place_scores(
            session,
            {issue(client, 'Ready chore with low priority')['number']: 2.0, issue(client, 'Decision waiting on a person')['number']: 1.0},
        )
        assert titles(ok(client.get(ISSUES))) == [
            'Ready chore with low priority',
            'Decision waiting on a person',
            'Ready bug with high priority',
            'Ready task without priority',
            'Filed by a hook as incoming',
        ]

    def test_an_empty_repo_asks_for_issues_on_no_repo(self, client):
        assert titles(ok(client.get(ISSUES, params={'repo': ''}))) == ['Ready chore with low priority']

    def test_the_label_filter_narrows(self, client):
        create(client, title='Labeled', labels=['area-cli'])
        assert titles(ok(client.get(ISSUES, params={'label': 'area-cli'}))) == ['Labeled']

    def test_search_reads_title_description_and_number(self, client):
        assert titles(ok(client.get(ISSUES, params={'search': 'log bug'}))) == ['Ready bug with high priority']
        assert titles(ok(client.get(ISSUES, params={'search': '"bug  with"'}))) == ['Ready bug with high priority']
        assert titles(ok(client.get(ISSUES, params={'search': '"high bug"'}))) == []
        bug = issue(client, 'Ready bug with high priority')['number']
        assert 'Ready bug with high priority' in titles(ok(client.get(ISSUES, params={'search': f'#{bug}'})))

    def test_blocked_narrows_before_the_limit(self, client):
        """The bug heads the list, so a limit taken first would leave nothing blocked to return."""
        create(client, title='Waits on the bug', depends_on=[issue(client, 'Ready bug with high priority')['number']])
        assert titles(ok(client.get(ISSUES, params={'blocked': 'true', 'limit': 1}))) == ['Waits on the bug']
        assert 'Waits on the bug' not in titles(ok(client.get(ISSUES, params={'blocked': 'false'})))

    def test_a_window_narrows_on_the_close(self, client):
        params = {'status': 'all', 'since': '2026-08-31T00:00:00Z', 'until': '2026-09-03T00:00:00Z'}
        assert titles(ok(client.get(ISSUES, params=params))) == ['Completed feature']

    def test_closed_by_reads_what_one_kind_of_closer_finished(self, client):
        """`claude-code/` is the attended sessions, apart from the unattended ones and the signed-in user."""
        for title, closer in (
            ('Attended', {'closed_by': 'claude-code/a1b2'}),
            ('Unattended', {'closed_by': 'claude-code-unattended/c3d4'}),
            ('Browser', {}),
        ):
            wrote(patch(client, create(client, title=title)['number'], status='completed', **closer))
        assert titles(ok(client.get(ISSUES, params={'status': 'completed', 'closed_by': 'claude-code/'}))) == ['Attended']


class TestReadyQueue:
    def test_building_leaves_out_decisions_and_incoming(self, client):
        assert titles(ready(client)) == [
            'Ready bug with high priority',
            'Ready task without priority',
            'Ready chore with low priority',
        ]

    def test_a_blocker_takes_the_place_of_what_it_gates(self, client):
        bug = issue(client, 'Ready bug with high priority')
        chore = issue(client, 'Ready chore with low priority')
        ok(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json={'depends_on': chore['number']}), status.HTTP_201_CREATED)

        queue = ready(client)
        assert titles(queue) == ['Ready chore with low priority', 'Ready task without priority']

    def test_a_someday_initiatives_issues_wait_until_it_is_reopened(self, client):
        task = issue(client, 'Ready task without priority')
        wrote(patch(client, task['number'], initiative='Ship the issue tracker'))
        ok(client.patch('/initiatives/Ship the issue tracker', json={'status': 'someday'}))
        assert task['title'] not in titles(ready(client))

        ok(client.patch('/initiatives/Ship the issue tracker', json={'status': 'active'}))
        assert task['title'] in titles(ready(client))

    def test_active_work_depending_on_a_someday_issue_brings_it_into_the_queue(self, client):
        task = issue(client, 'Ready task without priority')
        bug = issue(client, 'Ready bug with high priority')
        wrote(patch(client, task['number'], initiative='Ship the issue tracker'))
        ok(client.patch('/initiatives/Ship the issue tracker', json={'status': 'someday'}))
        ok(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json={'depends_on': task['number']}), status.HTTP_201_CREATED)

        queue = ready(client)
        assert queue[0]['title'] == task['title']
        [waited_on], [waiting] = issue(client, bug['title'])['depends_on'], issue(client, task['title'])['blocks']
        assert (waited_on['initiative']['status'], waiting['initiative']) == ('someday', None)

        wrote(patch(client, bug['number'], status='completed'))
        assert task['title'] not in titles(ready(client))

    def test_an_issue_is_autofixable_only_set_true_with_no_parent_or_initiative_saying_false(self, client):
        bug = issue(client, 'Ready bug with high priority')
        task = issue(client, 'Ready task without priority')
        detail = refused(client.post(ISSUES, json={'title': 'Filed with no choice'}), 422)
        unset = wrote(client.post(ISSUES, json={'title': 'Filed into an initiative', 'initiative': 'Ship the issue tracker'}), 201)
        wrote(patch(client, task['number'], autofix=True, initiative='Ship the issue tracker'))
        ok(client.patch('/initiatives/Ship the issue tracker', json={'autofix': False}))
        parent = create(client, title='Parent with autofix off', autofix=False)
        child = create(client, title='Child of that parent', parent=parent['number'], autofix=True)
        two_repos = create(client, title='Reaches two repos', autofix=True, footprint=[{'repo': 'webapp'}, {'repo': 'mobile'}])

        assert '--autofix' in detail and '--autofix=false' in detail
        assert unset['autofix'] is False
        assert titles(ready(client, autofixable=True)) == ['Ready chore with low priority', two_repos['title']]
        everything = {bug['title'], task['title'], child['title'], unset['title'], two_repos['title'], 'Ready chore with low priority'}
        assert set(titles(ready(client))) == everything
        assert issue(client, task['title'])['is_autofixable'] is False
        assert issue(client, two_repos['title'])['is_autofixable'] is True

    def test_a_closed_issue_still_counts_as_a_child_and_keeps_its_autofix_answer(self, client):
        """Readiness reads unclosed issues only, so a closed one's answers come from its own row and its parent's."""
        withholding = create(client, title='Open parent with autofix off', autofix=False)
        closed_parent = create(client, title='Closed parent with autofix on', autofix=True)
        under_withholding = create(client, title='Closed under a withholding parent', parent=withholding['number'], autofix=True)
        under_closed = create(client, title='Closed under a closed parent', parent=closed_parent['number'], autofix=True)
        create(client, title='Open child', parent=withholding['number'], autofix=True)
        for closing in (under_withholding, under_closed, closed_parent):
            wrote(patch(client, closing['number'], status='completed'))

        parent = issue(client, withholding['title'])
        assert (parent['child_count'], parent['open_child_count']) == (2, 1)
        assert issue(client, closed_parent['title'])['child_count'] == 1
        assert issue(client, under_withholding['title'])['is_autofixable'] is False
        assert issue(client, under_closed['title'])['is_autofixable'] is True
        listed = titles(ok(client.get(ISSUES, params={'status': 'completed', 'autofixable': True})))
        assert listed == [closed_parent['title'], under_closed['title']]

    def test_free_keeps_the_issues_in_no_initiative_in_score_order_beside_autofixable(self, seeded):
        client, session = seeded
        worth_more = create(client, title='Autofixable and worth more', autofix=True)
        create(client, title='Autofixable inside a plan', autofix=True, initiative='Ship the issue tracker')
        place_scores(session, {worth_more['number']: 2.0})
        assert titles(ready(client, free=True, autofixable=True)) == ['Autofixable and worth more', 'Ready chore with low priority']
        assert 'Autofixable inside a plan' not in titles(ready(client, free=True))
        assert 'Autofixable inside a plan' in titles(ready(client, free=False))

    def test_a_parent_with_an_open_child_is_not_ready(self, client):
        bug = issue(client, 'Ready bug with high priority')
        create(client, parent=bug['number'])
        assert issue(client, bug['title'])['is_ready'] is False

    def test_a_deferred_issue_waits_for_its_day_in_the_readers_zone(self, client):
        """UTC+14 and UTC-11 are 25 hours apart, so their calendars never share a day."""
        task = issue(client, 'Ready task without priority')
        ahead = dt.datetime.now(ZoneInfo('Pacific/Kiritimati')).date().isoformat()
        wrote(patch(client, task['number'], deferred_until_date=ahead))
        assert task['title'] in titles(ready(client, timezone='Pacific/Kiritimati'))
        assert task['title'] not in titles(ready(client, timezone='Pacific/Pago_Pago'))

    def test_an_issue_waiting_on_an_outside_event_is_not_ready_until_the_event_is_cleared(self, client):
        task = issue(client, 'Ready task without priority')
        wrote(patch(client, task['number'], waits_on_event='the first Flux alert files an inbox row'))
        waiting = issue(client, task['title'])
        assert (waiting['is_ready'], waiting['waits_on_event']) == (False, 'the first Flux alert files an inbox row')
        assert task['title'] not in titles(ready(client))
        wrote(patch(client, task['number'], waits_on_event=''))
        assert issue(client, task['title'])['waits_on_event'] is None
        assert task['title'] in titles(ready(client))


class TestStatusTransitions:
    def test_completing_stamps_the_close_and_ends_the_claim_and_its_worklog_naming_both(self, client):
        bug = issue(client, 'Ready bug with high priority')
        ok(client.post('/claims', json={'record': bug['number'], 'holder': 'agent'}))
        answer = ok(patch(client, bug['number'], status='completed', closed_by='claude-code/a1b2'))
        done = answer['issue']
        assert done['closed_ts'] is not None
        assert [(effect['code'], effect['record']) for effect in answer['side_effects']] == [
            ('claim_ended', bug['number']),
            ('worklog_ended', bug['number']),
        ]
        assert done['claim'] is None
        assert [(claim['ending'], claim['ended_by']) for claim in done['claims']] == [('completed', 'claude-code/a1b2')]
        worklog = ok(client.get(f'/worklogs/{done["claims"][0]["worklog"]}'))
        assert (worklog['outcome'], worklog['ended_by']) == ('completed', 'claude-code/a1b2')

    def test_a_close_records_the_actor_the_caller_names(self, client):
        bug = issue(client, 'Ready bug with high priority')
        done = wrote(patch(client, bug['number'], status='completed', closed_by='claude-code/a1b2'))
        assert done['closed_by'] == 'claude-code/a1b2'

    def test_a_close_naming_no_actor_records_the_signed_in_person(self, client):
        """A close naming nobody records the subject of the token it arrives with."""
        bug = issue(client, 'Ready bug with high priority')
        done = wrote(patch(client, bug['number'], status='completed'))
        assert done['closed_by'] == TEST_PERSON.subject

    def test_a_move_between_closed_statuses_keeps_who_closed_it(self, client):
        task = issue(client, 'Ready task without priority')
        wrote(patch(client, task['number'], status='completed', closed_by='first-closer'))
        canceled = wrote(patch(client, task['number'], status='canceled', status_reason='Not needed'))
        assert canceled['closed_by'] == 'first-closer'

    def test_closed_by_is_sent_only_with_a_close(self, client):
        task = issue(client, 'Ready task without priority')
        detail = refused(patch(client, task['number'], title='Renamed', closed_by='someone'), 422)
        assert 'closed_by' in detail

    def test_reopening_clears_the_close_the_reason_and_the_duplicate(self, client):
        bug = issue(client, 'Ready bug with high priority')
        task = issue(client, 'Ready task without priority')
        wrote(patch(client, task['number'], status='canceled', status_reason='Same bug', duplicate_of=bug['number']))
        reopened = wrote(patch(client, task['number'], status='open'))
        assert (reopened['closed_ts'], reopened['closed_by'], reopened['status_reason'], reopened['duplicate_of']) == (
            None,
            None,
            None,
            None,
        )

    def test_canceling_needs_a_reason_or_a_duplicate(self, client):
        task = issue(client, 'Ready task without priority')
        refused(patch(client, task['number'], status='canceled'), 422)
        bug = issue(client, 'Ready bug with high priority')
        canceled = wrote(patch(client, task['number'], status='canceled', duplicate_of=bug['number']))
        assert canceled['duplicate_of']['number'] == bug['number']

    def test_a_reason_belongs_only_to_a_canceled_issue(self, client):
        task = issue(client, 'Ready task without priority')
        refused(patch(client, task['number'], status_reason='Because'), 422)

    def test_a_duplicate_link_belongs_only_to_a_canceled_issue(self, client):
        task = issue(client, 'Ready task without priority')
        bug = issue(client, 'Ready bug with high priority')
        refused(patch(client, task['number'], duplicate_of=bug['number']), 422)

    def test_a_parent_is_not_completed_while_a_child_is_open(self, client):
        bug = issue(client, 'Ready bug with high priority')
        child = create(client, parent=bug['number'])
        detail = refused(patch(client, bug['number'], status='completed'), 409)
        assert f'#{child["number"]}' in detail

    def test_reopening_a_child_reopens_each_completed_ancestor(self, client):
        top = issue(client, 'Ready bug with high priority')
        middle = create(client, title='Middle', parent=top['number'])
        bottom = create(client, title='Bottom', parent=middle['number'])
        for finished in (bottom, middle, top):
            wrote(patch(client, finished['number'], status='completed'))

        answer = ok(patch(client, bottom['number'], status='open'))

        effects = [(effect['code'], effect['record']) for effect in answer['side_effects']]
        assert effects == [('ancestor_reopened', middle['number']), ('ancestor_reopened', top['number'])]
        for reopened in (middle, top):
            row = ok(client.get(f'{ISSUES}/{reopened["number"]}'))
            assert (row['status'], row['closed_ts'], row['closed_by']) == ('open', None, None)

    def test_a_reopen_that_moves_the_child_leaves_the_old_parent_completed(self, client):
        old = create(client, title='Old parent')
        new = create(client, title='New parent')
        child = create(client, title='Moving child', parent=old['number'])
        wrote(patch(client, child['number'], status='completed'))
        wrote(patch(client, old['number'], status='completed'))

        wrote(patch(client, child['number'], status='open', parent=new['number']))

        assert ok(client.get(f'{ISSUES}/{old["number"]}'))['status'] == 'completed'


class TestEdges:
    def test_a_dependency_cycle_is_refused_with_its_path(self, client):
        bug = issue(client, 'Ready bug with high priority')
        task = issue(client, 'Ready task without priority')
        ok(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json={'depends_on': task['number']}), status.HTTP_201_CREATED)
        detail = refused(client.post(f'{ISSUES}/{task["number"]}/dependencies', json={'depends_on': bug['number']}), 409)
        assert f'#{task["number"]} → #{bug["number"]} → #{task["number"]}' in detail

    def test_a_parent_cannot_become_its_own_childs_child(self, client):
        bug = issue(client, 'Ready bug with high priority')
        child = create(client, parent=bug['number'])
        refused(patch(client, bug['number'], parent=child['number']), 409)

    def test_a_closed_issue_takes_no_new_open_child(self, client):
        completed = issue(client, 'Completed feature')
        task = issue(client, 'Ready task without priority')
        assert 'completed' in refused(client.post(ISSUES, json={'autofix': False, 'title': 'x', 'parent': completed['number']}), 409)
        assert 'completed' in refused(patch(client, task['number'], parent=completed['number']), 409)

    def test_a_dependency_is_added_once(self, client):
        bug = issue(client, 'Ready bug with high priority')
        task = issue(client, 'Ready task without priority')
        edge = {'depends_on': task['number']}
        ok(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json=edge), status.HTTP_201_CREATED)
        refused(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json=edge), 409)

    def test_removing_a_dependency_unblocks(self, client):
        bug = issue(client, 'Ready bug with high priority')
        task = issue(client, 'Ready task without priority')
        ok(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json={'depends_on': task['number']}), status.HTTP_201_CREATED)
        removed = ok(client.delete(f'{ISSUES}/{bug["number"]}/dependencies/{task["number"]}'))['issue']
        assert (removed['depends_on'], removed['is_blocked']) == ([], False)
        refused(client.delete(f'{ISSUES}/{bug["number"]}/dependencies/{task["number"]}'), 404)

    def test_a_merge_edge_leaves_the_dependent_ready_and_names_the_hold_until_the_other_closes(self, client):
        bug = issue(client, 'Ready bug with high priority')
        chore = issue(client, 'Ready chore with low priority')
        edge = {'depends_on': chore['number'], 'holds': 'merge'}
        held = ok(client.post(f'/records/{bug["number"]}/dependencies', json=edge), status.HTTP_201_CREATED)['issue']
        assert (held['is_ready'], held['is_blocked'], held['blocked_by']) == (True, False, [])
        assert [(end['number'], end['holds']) for end in held['depends_on']] == [(chore['number'], 'merge')]
        assert [hold['number'] for hold in held['merge_held_by']] == [chore['number']]

        wrote(patch(client, chore['number'], status='completed'))
        assert issue(client, bug['title'])['merge_held_by'] == []

    def test_closing_a_blocker_unblocks(self, client):
        bug = issue(client, 'Ready bug with high priority')
        task = issue(client, 'Ready task without priority')
        ok(client.post(f'{ISSUES}/{bug["number"]}/dependencies', json={'depends_on': task['number']}), status.HTTP_201_CREATED)
        wrote(patch(client, task['number'], status='completed'))
        assert issue(client, bug['title'])['is_ready'] is True

    def test_relabeling_replaces_the_set(self, client):
        created = create(client, labels=['area-api'])
        assert wrote(patch(client, created['number'], labels=['area-cli', 'needs-design']))['labels'] == ['area-cli', 'needs-design']
        assert wrote(patch(client, created['number'], labels=[]))['labels'] == []


class TestRank:
    def test_moving_before_places_it_directly_ahead(self, client):
        first = create(client, title='First step', initiative='Ship the issue tracker')
        later = create(client, title='Filed later', initiative='Ship the issue tracker')
        ok(client.post(f'{ISSUES}/{later["number"]}/rank', json={'before': first['number']}))
        assert titles(ok(client.get(ISSUES, params={'initiative': 'Ship the issue tracker'}))) == ['Filed later', 'First step']

    def test_moving_after_lands_between_the_neighbors(self, client):
        first = create(client, title='First step', initiative='Ship the issue tracker')
        create(client, title='Middle', initiative='Ship the issue tracker')
        last = create(client, title='Last', initiative='Ship the issue tracker')
        ok(client.post(f'{ISSUES}/{last["number"]}/rank', json={'after': first['number']}))
        assert titles(ok(client.get(ISSUES, params={'initiative': 'Ship the issue tracker'}))) == ['First step', 'Last', 'Middle']

    def test_an_issue_moves_only_among_its_initiatives_issues(self, client):
        step = create(client, title='A step', initiative='Ship the issue tracker')
        bug = issue(client, 'Ready bug with high priority')
        refused(client.post(f'{ISSUES}/{step["number"]}/rank', json={'before': bug['number']}), 409)

    def test_one_neighbor_exactly(self, client):
        bug = issue(client, 'Ready bug with high priority')
        refused(client.post(f'{ISSUES}/{bug["number"]}/rank', json={}), 422)

    def test_an_issue_is_not_ranked_beside_itself(self, client):
        bug = issue(client, 'Ready bug with high priority')
        refused(client.post(f'{ISSUES}/{bug["number"]}/rank', json={'before': bug['number']}), 422)


def test_an_older_clis_priority_is_refused_on_issue_and_idea_writes_and_the_issue_filter(client):
    bug = issue(client, 'Ready bug with high priority')
    idea = ok(client.post('/ideas', json={'title': 'An idea'}), status.HTTP_201_CREATED)['idea']
    for response in (
        client.post(ISSUES, json={'autofix': False, 'title': 'Filed with a tier', 'priority': 1}),
        patch(client, bug['number'], priority=1),
        client.post('/ideas', json={'title': 'Filed with a tier', 'priority': 2}),
        client.patch(f'/ideas/{idea["number"]}', json={'priority': 2}),
    ):
        answer = ok(response, status.HTTP_422_UNPROCESSABLE_CONTENT)
        assert (answer['code'], answer['field']) == ('unknown_field', 'priority')
    assert 'band' in refused(client.get(ISSUES, params={'priority': 1}), status.HTTP_422_UNPROCESSABLE_CONTENT)


def test_the_vocabulary_lists_values_in_lifecycle_order(client):
    vocabulary = ok(client.get('/vocabulary'))
    assert vocabulary['issue_statuses'] == ['incoming', 'open', 'completed', 'canceled']
    assert [label['slug'] for label in vocabulary['labels']] == ['area-api', 'area-cli', 'needs-design']
