"""The order open issues and initiatives come due for a check, which `GET /checks/due` answers.

slate decides what is due, so two readers, or one that restarted, read the same answer and keep no
state of their own. Each record comes due at the first rung it meets:

1. `incoming`: an issue nobody has accepted yet, with no check in `head_days`, oldest first. An
   upkeep pass takes every one, so none waits behind another
2. `requested`: a record someone marked to be checked next
3. `never_checked`: a record with no check, in queue order
4. `queue_head`: one of the queue's first `head_rows` rows whose last check is `head_days` old
5. `stale`: any other record whose last check is `days` old

A person's mark comes next after the incoming issues, the oldest mark first, then the records never
checked. A service client's mark, such as a commit that changed a file the record names, joins the
queue's head and the stale records in one list in today's order. So an upkeep pass, which takes a
batch of what is due, checks the work about to be taken first, and reaches the rest of the backlog
as the higher rows clear.

A record a live claim holds is never due, because a worker holds it. That counts each issue to build
in the plan of a claimed initiative, as the queue lists it under that holder, through the same
`holding_claim`. Ideas hold no work yet to check, and a closed record holds none any more, so
neither is ever due.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.config import CheckSettings
from slate.config import get_settings
from slate.models.record import Kind
from slate.schemas.queue import Step
from slate.schemas.record_check import DueBecause
from slate.services.claim_views import live_claims_on_every_record
from slate.services.footprint import first_repo
from slate.services.footprint import footprint_views
from slate.services.footprint import members_by_number
from slate.services.held_plans import held_plans
from slate.services.held_plans import holding_claim
from slate.services.held_plans import issue_step
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import QueueKey
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.likely_duplicates import likely_duplicates_of_open
from slate.services.open_records import is_open
from slate.services.record_checks import CHECK_REQUEST_COLUMNS
from slate.services.record_checks import check_request_of
from slate.services.record_checks import latest_checks
from slate.services.work_queue import queue_as_measured

INCOMING = 'incoming'


@dataclass(frozen=True)
class Candidate:
    """An open issue or initiative."""

    number: int
    kind: Literal['issue', 'initiative']
    title: str
    status: str
    created_ts: dt.datetime
    queue_key: QueueKey
    check_request: schemas.CheckRequest | None
    # The step an issue's queue row asks for, which decides whether a claimed plan holds it.
    step: Step | None


def open_candidates(session: Session, readiness: IssueReadiness) -> list[Candidate]:
    marks = (models.Record.placed_score, *CHECK_REQUEST_COLUMNS)
    issues = session.execute(
        select(
            models.Issue.id,
            models.Issue.number,
            models.Issue.title,
            models.Issue.type,
            models.Issue.status,
            models.Issue.created_ts,
            *marks,
        )
        .join(models.Record, models.Record.number == models.Issue.number)
        .where(is_open(Kind.ISSUE))
    ).all()
    initiatives = session.execute(
        select(
            models.Initiative.number,
            models.Initiative.name,
            models.Initiative.status,
            models.Initiative.created_ts,
            *marks,
        )
        .join(models.Record, models.Record.number == models.Initiative.number)
        .where(is_open(Kind.INITIATIVE))
    ).all()
    return [
        *(
            Candidate(
                number=row.number,
                kind='issue',
                title=row.title,
                status=row.status,
                created_ts=row.created_ts,
                queue_key=readiness.issue_sort_key(row.id, row.placed_score, row.number),
                check_request=check_request_of(row),
                step=issue_step(row.type),
            )
            for row in issues
        ),
        *(
            Candidate(
                number=row.number,
                kind='initiative',
                title=row.name,
                status=row.status,
                created_ts=row.created_ts,
                queue_key=readiness.record_sort_key(row.number, row.placed_score),
                check_request=check_request_of(row),
                step=None,
            )
            for row in initiatives
        ),
    ]


def due_checks(session: Session, zone: str, settings: CheckSettings, limit: int | None) -> list[schemas.DueCheck]:
    now = calendar_now(zone)[1]
    readiness = measure_readiness(session, now, zone)
    held = live_claims_on_every_record(session, now)
    plans = held_plans(session, held)
    candidates = [
        candidate
        for candidate in open_candidates(session, readiness)
        if holding_claim(candidate.number, candidate.step, held, plans) is None
    ]
    checks = latest_checks(session, [candidate.number for candidate in candidates])
    head = queue_as_measured(session, zone, now, readiness, schemas.QueueFilter.model_validate({}), settings.head_rows).queue
    head_place = {row.number: place for place, row in enumerate(head)}
    head_cutoff, cutoff = now - dt.timedelta(days=settings.head_days), now - dt.timedelta(days=settings.days)

    service = get_settings().oidc.service_client_id_prefix
    incoming: list[tuple[Any, Candidate]] = []
    marked: list[tuple[Any, Candidate]] = []
    never: list[tuple[Any, Candidate]] = []
    in_order: list[tuple[Any, DueBecause, Candidate]] = []
    since: dict[int, dt.datetime] = {}
    head_age, age = now - head_cutoff, now - cutoff
    for candidate in candidates:
        last = checks.get(candidate.number)
        request = candidate.check_request
        if candidate.kind == 'issue' and candidate.status == INCOMING and (last is None or last.checked_ts < head_cutoff):
            incoming.append(((candidate.created_ts, candidate.number), candidate))
            since[candidate.number] = candidate.created_ts if last is None else last.checked_ts + head_age
        elif request is not None and not request.requested_by.startswith(service):
            marked.append(((request.requested_ts, candidate.number), candidate))
            since[candidate.number] = request.requested_ts
        elif last is None:
            never.append((candidate.queue_key, candidate))
            since[candidate.number] = candidate.created_ts
        elif request is not None:
            in_order.append((candidate.queue_key, 'requested', candidate))
            since[candidate.number] = request.requested_ts
        elif candidate.number in head_place and last.checked_ts < head_cutoff:
            in_order.append((candidate.queue_key, 'queue_head', candidate))
            since[candidate.number] = last.checked_ts + head_age
        elif last.checked_ts < cutoff:
            in_order.append((candidate.queue_key, 'stale', candidate))
            since[candidate.number] = last.checked_ts + age

    def first_of(placed: list[tuple[Any, Candidate]]) -> list[Candidate]:
        return [candidate for _, candidate in sorted(placed, key=lambda pair: pair[0])]

    due: list[tuple[DueBecause, Candidate]] = [
        *(('incoming', candidate) for candidate in first_of(incoming)),
        *(('requested', candidate) for candidate in first_of(marked)),
        *(('never_checked', candidate) for candidate in first_of(never)),
        *((rung, candidate) for _, rung, candidate in sorted(in_order, key=lambda placed: placed[0])),
    ]
    if limit is not None:
        due = due[:limit]
    duplicates = likely_duplicates_of_open(session, [candidate.number for _, candidate in due])
    members = members_by_number(session, [candidate.number for _, candidate in due if candidate.kind == 'issue'])
    return [
        schemas.DueCheck(
            number=candidate.number,
            kind=candidate.kind,
            title=candidate.title,
            status=candidate.status,
            footprint=footprint_views(members.get(candidate.number, ())),
            repo=first_repo(members.get(candidate.number, ())),
            due_because=rung,
            due_since=since[candidate.number],
            last_check=checks.get(candidate.number),
            check_request=candidate.check_request,
            likely_duplicates=[
                schemas.RecordSummary(number=match.number, kind=match.kind, title=match.title)
                for match in duplicates.get(candidate.number, [])
            ],
        )
        for rung, candidate in due
    ]
