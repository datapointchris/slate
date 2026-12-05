import pytest

from slate import schemas
from slate.services.issue_landing import landing


@pytest.mark.parametrize(
    ('description', 'kind', 'line'),
    [
        (
            'Resume a sync.\n\nLands: a pull request with one review round.',
            'pull-request-with-round',
            'a pull request with one review round.',
        ),
        ('Lands: a pull request, no review round.', 'pull-request', 'a pull request, no review round.'),
        ('Lands: main, with no pull request.', 'main', 'main, with no pull request.'),
        ('Lands: no commit. Each fill is a comment.', 'no-commit', 'no commit. Each fill is a comment.'),
        (
            'Lands: main.\n\nLater the plan moved.\nLands: a pull request with one review round.',
            'pull-request-with-round',
            'a pull request with one review round.',
        ),
        ('Lands: wherever it fits.', 'unknown', 'wherever it fits.'),
        ('**Lands:** main', 'unknown', None),
        ('No landing named.', 'unknown', None),
        (None, 'unknown', None),
    ],
)
def test_the_last_lands_line_at_a_line_start_decides_the_kind(description, kind, line):
    assert landing(description) == schemas.Landing(kind=kind, line=line)
