"""Which plans in a cut of the active initiatives change the same files, every open issue of each counted, ready or blocked."""

from typing import Annotated
from typing import Literal

from pydantic import Field

from slate.schemas.pursuit import PursuitSummary
from slate.schemas.wire_model import WireModel


class SharedPathsPlan(WireModel):
    """One initiative in the cut, with who holds it and how much of the tree its open issues name."""

    number: int
    name: str
    holder: Annotated[str | None, Field(description="The live claim's holder; null where no claim holds it")]
    issues_naming_paths: Annotated[int, Field(description='Its open issues that name a repo and at least one path')]
    paths: Annotated[int, Field(description='The distinct `<repo>:<path>` those issues name')]


class SharedPathsPair(WireModel):
    """Two initiatives in the cut whose open issues change the same files."""

    initiatives: Annotated[tuple[int, int], Field(description='The two initiatives, the lower number first')]
    paths: Annotated[
        list[str],
        Field(description='Each `<repo>:<path>` that `meeting` finds between their open issues in either direction, sorted'),
    ]


class SharedPaths(WireModel):
    """A cut of the active initiatives, and each pair in it that shares a path.

    The default cut is every claimed active initiative, then the unclaimed ones that come next in
    the queue's order of initiatives. A pursuit's cut is every active initiative in it. Claimed
    plans come first, and each part keeps the queue's order. The read leaves out a pair that
    shares no path.
    """

    schema_version: Annotated[
        Literal[1],
        Field(description='The version of this shape. A reader refuses any other, so a reshaped answer never reads as no pair'),
    ] = 1
    pursuit: Annotated[PursuitSummary | None, Field(description='The pursuit the cut is narrowed to; null for the default cut')]
    next_in_order: Annotated[
        int | None, Field(description='How many unclaimed initiatives the default cut takes after the claimed; null under a pursuit')
    ]
    plans: list[SharedPathsPlan]
    pairs: list[SharedPathsPair]
