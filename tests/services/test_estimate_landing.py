import pytest

from slate.services.estimates import landing


@pytest.mark.parametrize(
    ('description', 'kind'),
    [
        ('Resume a sync.\n\nLands: a pull request with one review round.', 'pull-request-with-round'),
        ('Lands: a pull request, no review round.', 'pull-request'),
        ('Lands: main, with no pull request.', 'main'),
        ('Lands: no commit. Each fill is a comment.', 'no-commit'),
        ('Lands: main.\n\nLater the plan moved.\nLands: a pull request with one review round.', 'pull-request-with-round'),
        ('**Lands:** main', 'unknown'),
        ('No landing named.', 'unknown'),
        (None, 'unknown'),
    ],
)
def test_the_lines_design_writes_read_as_initiative_preflights_landing_of_reads_them(description, kind):
    """The last `Lands:` line at a line start decides, so slate and preflight's critical path sort an issue alike."""
    assert landing(description) == kind
