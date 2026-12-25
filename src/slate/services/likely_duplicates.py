"""Name the open records a new one reads like, so whoever files it sees the work it may repeat.

Likeness is the Dice coefficient over the stemmed words of two titles: twice the stems they share,
over the stems the two hold. Postgres' English text search config stems and drops stop words, so
`transcripts` meets `transcript` and `the` counts for nothing. `docs/records.md` gives the
measurement behind the bar. A filing goes through whatever it finds, and each match is a warning.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from functools import cache

from sqlalchemy import ColumnElement
from sqlalchemy import ColumnExpressionArgument
from sqlalchemy import Text
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import literal_column
from sqlalchemy import null
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import REGCONFIG
from sqlalchemy.orm import Session

from slate import models
from slate.models.record import Kind
from slate.services.footprint import member_repos
from slate.services.open_records import is_open
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

DUPLICATE_LIKENESS = 0.45
MOST_NAMED = 3

ENGLISH = literal_column("'english'", REGCONFIG)
# What an idea or an initiative reaches, beside an issue's member repos.
NO_REPOS = null().cast(ARRAY(Text))


def stems(column: ColumnExpressionArgument[str]) -> ColumnElement[list[str]]:
    return func.tsvector_to_array(func.to_tsvector(ENGLISH, column), type_=ARRAY(Text))


@dataclass(frozen=True)
class OpenRecord:
    number: int
    kind: str
    title: str
    repos: frozenset[str]
    stems: frozenset[str]


def dice(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


@cache
def fewest_shared(held: int) -> int:
    """The fewest stems that a title holding `held` shares with any title reading like it.

    Two titles sharing a count of stems read most alike where the other holds no stem beside them.
    """
    return next((shared for shared in range(1, held + 1) if 2 * shared / (held + shared) >= DUPLICATE_LIKENESS), 1)


def open_record_titles():
    """Every open record of every kind, with its title's stems."""
    return union_all(
        select(models.Issue.number, literal(Kind.ISSUE.value), models.Issue.title, member_repos(), stems(models.Issue.title)).where(
            is_open(Kind.ISSUE)
        ),
        select(
            models.Initiative.number, literal(Kind.INITIATIVE.value), models.Initiative.name, NO_REPOS, stems(models.Initiative.name)
        ).where(is_open(Kind.INITIATIVE)),
        select(models.Idea.number, literal(Kind.IDEA.value), models.Idea.title, NO_REPOS, stems(models.Idea.title)).where(
            is_open(Kind.IDEA)
        ),
    )


def open_records(session: Session) -> list[OpenRecord]:
    return [
        OpenRecord(row[0], row[1], row[2], frozenset(row[3] or ()), frozenset(row[4] or ()))
        for row in session.execute(open_record_titles()).all()
    ]


def most_alike(number: int, title_stems: frozenset[str], repos: Collection[str], candidates: list[OpenRecord]) -> list[OpenRecord]:
    """The candidates whose titles read most like the one `title_stems` holds, most alike first.

    Two records whose footprints reach repos and share none are different work, however alike their
    titles read. A record on no repo, which every idea and initiative is, is read against every other.
    """
    scored = []
    for record in candidates:
        if record.number == number or (repos and record.repos and record.repos.isdisjoint(repos)):
            continue
        if (likeness := dice(title_stems, record.stems)) >= DUPLICATE_LIKENESS:
            scored.append((likeness, record))
    scored.sort(key=lambda pair: (-pair[0], -pair[1].number))
    return [record for _, record in scored[:MOST_NAMED]]


def likely_duplicates(
    session: Session, number: int, title: str, repos: Collection[str], filed_under: int | None = None
) -> list[OpenRecord]:
    """The open records whose titles read most like `title`, most alike first.

    An issue filed under an initiative shares its words by design, so the initiative `filed_under`
    names is left out.
    """
    filed = frozenset(session.scalar(select(stems(literal(title)))) or ())
    candidates = [record for record in open_records(session) if record.number != filed_under]
    return most_alike(number, filed, repos, candidates)


def likely_duplicates_of_open(session: Session, numbers: list[int]) -> dict[int, list[OpenRecord]]:
    """Each open record's likely duplicates among the others, by number, from one read of every open title.

    Two titles that match share at least `fewest_shared` stems. So each title sets aside one stem
    fewer than that, its most common ones, and any match still shares a stem among the rest. This is
    the prefix filter of a set-similarity join. Scoring every open record would find nothing more.
    The work still grows with the square of the open records, because more titles repeat each stem.
    """
    if not numbers:
        return {}
    candidates = open_records(session)
    by_number = {record.number: record for record in candidates}
    titles_holding = Counter(stem for record in candidates for stem in record.stems)

    def rarest(record: OpenRecord) -> list[str]:
        """The stems that `record` is indexed and looked up by, rarest first, in one order for every title."""
        ordered = sorted(record.stems, key=lambda stem: (titles_holding[stem], stem))
        return ordered[: len(ordered) - fewest_shared(len(ordered)) + 1]

    holding: dict[str, list[OpenRecord]] = {}
    for candidate in candidates:
        for stem in rarest(candidate):
            holding.setdefault(stem, []).append(candidate)

    def sharing_a_rare_stem(record: OpenRecord) -> list[OpenRecord]:
        sharing: dict[int, OpenRecord] = {}
        for stem in rarest(record):
            sharing.update((other.number, other) for other in holding[stem])
        return list(sharing.values())

    return {
        number: most_alike(number, record.stems, record.repos, sharing_a_rare_stem(record))
        for number in numbers
        if (record := by_number.get(number)) is not None
    }


def warn_likely_duplicates(
    session: Session, number: int, title: str, repos: Collection[str], effects: WriteEffects, filed_under: int | None = None
) -> None:
    for record in likely_duplicates(session, number, title, repos, filed_under):
        effects.warn(
            WriteEffectCode.POSSIBLE_DUPLICATE,
            f'#{record.number} {record.title!r}, an open {record.kind}, reads like #{number}. Check it is not the same work.',
            record.number,
        )
