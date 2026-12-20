import datetime as dt

from slate.models import Initiative
from slate.models import Issue
from slate.models import IssueLabel
from slate.models.footprint_member import declared_members

# Three ready issues, one decision, one incoming and one completed. The default
# list reads the five unclosed ones, and the ready queue the first three.
BASE_DATA: list[Issue] = [
    Issue(
        title='Ready bug with high priority',
        description='Repro is in the attached log',
        acceptance='The regression test passes',
        footprint=declared_members('webapp'),
        type='bug',
        status='open',
        priority=2,
        rank=1.0,
    ),
    Issue(title='Ready task without priority', footprint=declared_members('dotfiles'), type='task', status='open', priority=0, rank=2.0),
    Issue(title='Ready chore with low priority', type='chore', status='open', priority=4, rank=3.0, autofix=True),
    Issue(title='Decision waiting on a person', footprint=declared_members('webapp'), type='decision', status='open', priority=3, rank=4.0),
    Issue(
        title='Filed by a hook as incoming', footprint=declared_members('dotfiles'), type='chore', status='incoming', priority=0, rank=5.0
    ),
    Issue(
        title='Completed feature',
        footprint=declared_members('webapp'),
        type='feature',
        status='completed',
        priority=2,
        rank=6.0,
        closed_ts=dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.UTC),
    ),
]

INITIATIVES: list[Initiative] = [
    Initiative(
        name='Ship the issue tracker',
        summary='Issues live apart from projects.',
        description='Issues apart from projects',
        priority=2,
        created_ts=dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC),
    ),
    Initiative(
        name='Retire the old capture path',
        summary='Nothing writes through it.',
        priority=0,
        created_ts=dt.datetime(2026, 7, 1, 12, 0, tzinfo=dt.UTC),
    ),
    Initiative(
        name='Finished migration', summary='Every row moved.', status='completed', closed_ts=dt.datetime(2026, 8, 1, 12, 0, tzinfo=dt.UTC)
    ),
]

LABELS: list[IssueLabel] = [
    IssueLabel(slug='area-api', group_slug='area', description='FastAPI endpoints'),
    IssueLabel(slug='area-cli', group_slug='area', description='The Go CLI'),
    IssueLabel(slug='needs-design', group_slug=None, description='The shape is not settled'),
]
