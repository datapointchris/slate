"""Several records read in one request: the record each number names, what the batch derives once, and each item in turn.

A retired number answers the record it leads to, and its item names it as `asked_as`. A batch is a
read that only its own callers send, so it follows every redirect, where a read of one record follows
only for a request that asks. A number that holds no record, or whose redirect leads nowhere, is
`missing`. An item whose composition raises is `failed`, with the error its read of one would have
answered, and every other item still answers. A database error is no one item's, because Postgres
aborts the request's transaction, so it fails the whole read as it fails a read of one.

Every item composes in the request's one session, one after another. The API's pool holds fewer
connections than its worker threads, and a burst of reads of one record has exhausted it, so a batch
starts no thread or task per item.

Each item composes under a child span of the request's that names its record as `slate.record.number`,
as a read of one names its record on the server span. Each item's statements nest under its span, so
a trace times each item, and a filter on one record's number finds the batch that read it.
"""

from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass

import structlog
from fastapi import HTTPException
from fastapi import status
from opentelemetry.trace import Tracer
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from slate import models
from slate.schemas.record_read import RecordBatchFailure
from slate.services.batch_derivations import BatchDerivations
from slate.services.initiative_views import counted_initiatives
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.issue_views import child_issues
from slate.services.issue_views import issue_views
from slate.services.read_derivations import Derivation
from slate.services.record_lookup import record_number
from slate.services.record_parts import records_parts_if
from slate.services.record_scores import scores_if
from slate.services.resources import kind_rows
from slate.tracing.named_work import RECORD_NUMBER

logger = structlog.get_logger()

# The most records one batch reads. Items compose in turn on the request's one connection, so the
# bound caps how long one request holds it. A chunk the CLI sends must finish inside its request
# timeout: on the scale-600 seed of 2026-12-29, 100 initiatives composed as resources in 4.2-8.4 s.
MOST_NUMBERS = 100


@dataclass(frozen=True)
class AskedRecord:
    """A number asked for, and the record holding it or the one its redirect leads to."""

    asked: int
    record: models.Record

    @property
    def asked_as(self) -> int | None:
        return None if self.asked == self.record.number else self.asked


@dataclass(frozen=True)
class ComposedBatch[T]:
    items: list[T]
    missing: list[int]
    failed: list[RecordBatchFailure]


def asked_numbers(refs: Sequence[str]) -> list[int]:
    """Each number `refs` names as `N` or `#N`, once each, in the order first named.

    A ref naming no number answers 422 `not_a_record_number`, and more than the bound answers 422
    `too_many_records`. Each carries its code, so a client tells either from a route that is not served.
    """
    numbers: list[int] = []
    for ref in refs:
        number = record_number(ref)
        if number is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={'message': f'{ref!r} is not a record number', 'code': 'not_a_record_number'},
            )
        numbers.append(number)
    distinct = list(dict.fromkeys(numbers))
    if len(distinct) > MOST_NUMBERS:
        message = f'a batch reads at most {MOST_NUMBERS} records, and {len(distinct)} were asked for; send the rest in another batch'
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail={'message': message, 'code': 'too_many_records'})
    return distinct


def records_asked(session: Session, numbers: list[int]) -> tuple[list[AskedRecord], list[int]]:
    """The record each number names, following a retired number one step to its record, and each number that names none."""
    held = {record.number: record for record in session.scalars(select(models.Record).where(models.Record.number.in_(numbers))).all()}
    unheld = [number for number in numbers if number not in held]
    leads: dict[int, int] = {}
    if unheld:
        redirects = select(models.RecordRedirect.number, models.RecordRedirect.to_number).where(models.RecordRedirect.number.in_(unheld))
        leads = dict(session.execute(redirects).all())
    if targets := [target for target in leads.values() if target not in held]:
        held |= {record.number: record for record in session.scalars(select(models.Record).where(models.Record.number.in_(targets))).all()}
    asked: list[AskedRecord] = []
    missing: list[int] = []
    for number in numbers:
        record = held.get(leads.get(number, number))
        if record is None:
            missing.append(number)
        else:
            asked.append(AskedRecord(number, record))
    return asked, missing


def derive_for_batch(session: Session, records: Collection[models.Record], zone: str, needed: Collection[Derivation]) -> BatchDerivations:
    """What every item reads, derived once: scores, readiness, rows, parts, and each issue's and initiative's view.

    Readiness is measured where an issue's selection needs it, or an initiative lists its unclosed issues.
    """
    now = calendar_now(zone)[1]
    scores = scores_if(needed, session, now, zone)
    rows = kind_rows(session, records)
    issues = [row for row in rows.values() if isinstance(row, models.Issue)]
    initiatives = [row for row in rows.values() if isinstance(row, models.Initiative)]
    measured = (issues and Derivation.READINESS in needed) or (initiatives and Derivation.ISSUES in needed)
    readiness = measure_readiness(session, now, zone) if measured else IssueReadiness.not_measured()
    children = child_issues(session, [issue.id for issue in issues]) if issues else {}
    return BatchDerivations(
        scores=scores,
        readiness=readiness,
        rows=rows,
        parts=records_parts_if(needed, session, [record.number for record in records]),
        issues={view.number: view for view in issue_views(session, issues, zone, readiness, scores, needed)} if issues else {},
        children={issue.number: children[issue.id] for issue in issues},
        initiatives={view.number: view for view in counted_initiatives(session, initiatives, scores, needed)} if initiatives else {},
    )


def failure_of(error: Exception) -> str:
    """The error that the item's read of one would have answered: a refusal's own sentence, else the 500's."""
    if isinstance(error, HTTPException):
        return str(error.detail.get('message', '')) if isinstance(error.detail, dict) else str(error.detail)
    return f'Internal server error: {type(error).__name__}'


type Composer[T] = Callable[[models.Record, int | None, BatchDerivations | None], T]


def compose_batch[T](
    session: Session, refs: Sequence[str], zone: str, needed: Collection[Derivation], compose: Composer[T], tracer: Tracer
) -> ComposedBatch[T]:
    """Each record that `refs` names, composed by `compose` from what the batch derived once, in the order asked.

    Where deriving across the batch raises, each item composes alone, as its read of one does, so a
    record that breaks the shared step fails only its own item.
    """
    asked, missing = records_asked(session, asked_numbers(refs))
    records = list({item.record.number: item.record for item in asked}.values())
    batch: BatchDerivations | None = None
    try:
        batch = derive_for_batch(session, records, zone, needed) if records else None
    except DBAPIError:
        raise
    except Exception:
        logger.exception('record_batch_derivations_failed', numbers=[record.number for record in records])
    items: list[T] = []
    failed: list[RecordBatchFailure] = []
    for item in asked:
        try:
            with tracer.start_as_current_span('compose batch record', attributes={RECORD_NUMBER: item.record.number}):
                items.append(compose(item.record, item.asked_as, batch))
        except DBAPIError:
            raise
        except Exception as error:
            logger.exception('record_batch_item_failed', number=item.asked, record_number=item.record.number)
            failed.append(RecordBatchFailure(number=item.asked, error=failure_of(error)))
    logger.info(
        'record_batch_read',
        asked=[item.asked for item in asked] + missing,
        followed={item.asked: item.record.number for item in asked if item.asked_as is not None},
        missing=missing,
        failed=[failure.number for failure in failed],
    )
    return ComposedBatch(items, missing, failed)
