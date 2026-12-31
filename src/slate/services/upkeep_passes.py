"""Upkeep passes: each reads the change feed since the last finished pass, computes what it can, and owes the rest.

This is a Kubernetes-style reconciler. A runner opens a pass only when `pending` says something
waits, starts an agent with the pass id, and finishes the pass once the agent exits. slate
computes each finding that needs no judgment: issues sharing paths, likely duplicates, numbers named without an
edge, clusters of free issues, records due for a check, issues naming no paths, and free issues and
ideas reaching no pursuit. Beside them it lists each unscored slot to judge a benefit for, and each
idea to size. The agent judges them with slate's ordinary verbs, each write stamped with the
pass. A finding stays owed until a stamped write to one of its records settles it, or the agent
leaves it, so a failed or unreached one heads the next brief. `SETTLED_ONLY_BY` names the kinds
that only one kind of write settles. A `due` finding settles only once its record stops being due: it is
checked, closed or accepted. The cursor moves only at a finish, so the changes are read once while
their findings carry.

`pending` answers `waiting` once `WAITING_RECORDS` records wait or one has waited `LONGEST_WAIT`,
as a producer sends a batch on its size or its linger time. A runner can then start passes one
after another until `waiting` turns false.

One pass is open at a time, under a lease that each stamped write renews. `assemble_brief` builds
what the agent reads, and `docs/upkeep.md` says why each part is there.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from functools import cached_property
from itertools import chain
from typing import Any
from uuid import UUID

import structlog
from fastapi import HTTPException
from fastapi import status
from sqlalchemy import BigInteger
from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import Text
from sqlalchemy import and_
from sqlalchemy import cast
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import not_
from sqlalchemy import null
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from slate import models
from slate import schemas
from slate.config import Settings
from slate.database.writer_settings import writes_stamped
from slate.models.record import Kind
from slate.models.record_change import TOUCHED_FIELDS
from slate.models.upkeep_pass import FINDING_KINDS
from slate.models.upkeep_pass import PASS_STAMP
from slate.models.upkeep_pass import pass_stamp
from slate.services.change_feed import Cursor
from slate.services.change_feed import after
from slate.services.change_feed import current_epoch
from slate.services.change_feed import cursor_of
from slate.services.change_feed import epoch_start
from slate.services.change_feed import in_epoch
from slate.services.change_feed import up_to
from slate.services.change_feed import visible_rows
from slate.services.change_feed import watermark
from slate.services.change_feed import watermark_age
from slate.services.check_due import due_checks
from slate.services.claim_views import live_claims_on_every_record
from slate.services.estimates import write_missing_estimates
from slate.services.footprint import FIRST_DECLARED_REPO
from slate.services.held_plans import holding_claims
from slate.services.idea_sizes import ideas_due_a_size
from slate.services.idea_sizes import size_view
from slate.services.issue_readiness import IssueReadiness
from slate.services.issue_readiness import measure_readiness
from slate.services.likely_duplicates import likely_duplicates_of_open
from slate.services.likely_duplicates import open_records
from slate.services.open_records import is_open
from slate.services.plan_overlaps import PathIssue
from slate.services.plan_overlaps import held_work
from slate.services.plan_overlaps import issue_pairs
from slate.services.plan_overlaps import open_issues_naming_paths
from slate.services.plan_overlaps import overlaps_with_held
from slate.services.plan_overlaps import plan_pairs
from slate.services.plan_overlaps import plans_of
from slate.services.plan_overlaps import shared_paths
from slate.services.record_changes import KIND_TABLES
from slate.services.record_changes import key_parts
from slate.services.record_changes import records_of_rows
from slate.services.record_changes import trail_key
from slate.services.record_checks import latest_checks
from slate.services.record_scores import OpenRecord
from slate.services.record_scores import place
from slate.services.record_scores import scorable_records
from slate.services.record_scores import score_all
from slate.services.record_scores import unscored_slots
from slate.services.record_summaries import record_summaries
from slate.services.upkeep_holds import held_fields
from slate.services.weights import weights_in_force
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

logger = structlog.get_logger()

Change = models.RecordChange
Pass = models.UpkeepPass
Finding = models.UpkeepFinding

# Longer than the longest stretch a runner's agent goes without a write, or its pass lapses under it.
# `renew` covers a longer read.
LEASE = dt.timedelta(minutes=90)
# The trail rows one pass covers, whatever they hold. `more_waiting` counts what waits past them.
BRIEF_CHANGES = 2000
# A pass has work once this many records wait, or once one of them has waited this long.
WAITING_RECORDS = 20
LONGEST_WAIT = dt.timedelta(hours=12)
# The records due for a check that one pass reads, incoming filings first.
DUE_BATCH = 20
# How long a `due` finding that two passes left unsettled stays out of the next ones.
SET_ASIDE_FOR = dt.timedelta(days=1)
# A cluster of free issues holds at least this many, each sharing a path and this many title stems with another.
CLUSTER_SIZE = 3
CLUSTER_SHARED_STEMS = 2
# The most ideas one pass lists for a size judgment, so a backlog of them drains over the next passes.
IDEAS_SIZED_PER_PASS = 50

# The fields a brief reads on each kind of record. A write by anyone but a pass to one of them, a
# record's filing or delete, or a change to an edge or a ref is what `pending` counts.
BRIEF_FIELDS = {
    models.Issue.__tablename__: ('title', 'description', 'acceptance', 'status', 'initiative_id', 'parent_id', 'type'),
    models.Initiative.__tablename__: ('name', 'summary', 'description', 'status'),
    models.Idea.__tablename__: ('title', 'description'),
}
# A footprint member's every write changes the repos and paths a brief reads.
BRIEF_EDGES = (
    models.IssueDependency.__tablename__,
    models.InitiativeDependency.__tablename__,
    models.RecordRef.__tablename__,
    models.FootprintMember.__tablename__,
)
# Writes that move scores without changing what a brief reads: a benefit or an idea's size judged by
# anyone but a pass, and a weights file applied. `pending` counts them as `rescorings`, apart from `changes`, so a
# runner places the slots again with a pass that starts no agent.
RESCORING_FIELDS = {
    models.Record.__tablename__: ('benefit_per_week', 'benefit_reason', 'benefit_unit'),
    models.Idea.__tablename__: ('size_issues',),
}
RESCORING_TABLES = (models.AppliedWeights.__tablename__,)
# The fields of each table that a judgment and a placement write: a benefit and a placed score on a
# record, and a size on an idea. A stamped write to them alone settles no finding, because it says
# nothing about what the finding names.
PLACEMENT_FIELDS = frozenset({'placed_score', 'placed_ts'})
JUDGMENT_FIELDS = {
    models.Record.__tablename__: frozenset({'benefit_per_week', 'benefit_reason', 'benefit_unit'}) | PLACEMENT_FIELDS,
    models.Idea.__tablename__: frozenset({'size_issues', 'size_reason', 'sized_description_hash'}),
}

# A number a text names as an issue: `#123`, or the numbers after `issue` or `issues`.
NAMED_NUMBER = re.compile(r'#(\d{2,7})\b')
NAMED_ISSUES = re.compile(r'\bissues?\s+((?:\d{2,7})(?:(?:,\s*|,?\s+and\s+|\s+to\s+)\d{2,7})*)', re.IGNORECASE)


def not_stamped() -> ColumnElement[bool]:
    return or_(Change.job_run_id.is_(None), not_(Change.job_run_id.like(f'{PASS_STAMP}%')))


def counted_change() -> ColumnElement[bool]:
    """A write a pass acts on: to a field a brief reads, or to an edge or a ref, by anyone but a pass."""
    fields = [
        and_(Change.table_name == table, or_(Change.operation != 'update', Change.changes.has_any(array(columns))))
        for table, columns in BRIEF_FIELDS.items()
    ]
    return and_(or_(*fields, Change.table_name.in_(BRIEF_EDGES)), not_stamped())


def rescoring_change() -> ColumnElement[bool]:
    """A write that moves scores and nothing a brief reads, by anyone but a pass: a benefit or a size judged, or a weights file applied."""
    fields = [
        and_(Change.table_name == table, Change.operation == 'update', Change.changes.has_any(array(columns)))
        for table, columns in RESCORING_FIELDS.items()
    ]
    return and_(or_(*fields, Change.table_name.in_(RESCORING_TABLES)), not_stamped())


def a_write() -> ColumnElement[bool]:
    """A row that changed more than the columns every write moves."""
    rest = Change.changes.op('-')(cast(array(sorted(TOUCHED_FIELDS)), ARRAY(Text)))
    return or_(Change.operation != 'update', rest != cast(literal('{}'), JSONB))


def settles_findings(row: Any) -> bool:
    """Whether a stamped row says anything about the records it reaches: anything but a judgment or a placement alone."""
    judgment = JUDGMENT_FIELDS.get(row.table_name)
    if judgment is None or row.operation != 'update':
        return True
    return bool(set(row.changes) - TOUCHED_FIELDS - judgment)


def names_paths(row: Any) -> bool:
    """A stamped write that leaves an issue's footprint naming paths."""
    return row.table_name == models.FootprintMember.__tablename__ and bool((row.changes.get('paths') or {}).get('new'))


def places_in_pursuit(row: Any) -> bool:
    return row.table_name == models.RecordPursuit.__tablename__ and row.operation == 'insert'


# The kinds that one kind of stamped write settles, and no other. A pass checks or accepts a filing
# that names no paths, and neither write names them, so any write settling it would settle it for good.
SETTLED_ONLY_BY: dict[str, Callable[[Any], bool]] = {'missing_paths': names_paths, 'no_pursuit': places_in_pursuit}


def filed_change() -> ColumnElement[bool]:
    return and_(Change.table_name.in_(list(BRIEF_FIELDS)), Change.operation == 'insert', not_stamped())


def refusal(message: str, code: str, **fields: Any) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={'message': message, 'code': code, **fields})


def moment(ts: dt.datetime | None) -> str:
    return '' if ts is None else f'{ts.astimezone(dt.UTC):%Y-%m-%d %H:%M UTC}'


def from_cursor(upkeep: Pass) -> Cursor:
    return Cursor(upkeep.epoch_id, upkeep.from_xact_id, upkeep.from_row_id)


def to_cursor(upkeep: Pass) -> Cursor:
    return Cursor(upkeep.epoch_id, upkeep.to_xact_id, upkeep.to_row_id)


def open_pass_row(session: Session, lock: bool = False) -> Pass | None:
    query = select(Pass).where(Pass.state == 'open')
    return session.scalars(query.with_for_update() if lock else query).first()


def last_finished(session: Session) -> Pass | None:
    return session.scalars(select(Pass).where(Pass.state == 'finished').order_by(Pass.id.desc()).limit(1)).first()


def next_start(session: Session, epoch: models.FeedEpoch) -> tuple[Cursor, bool]:
    """Where the next pass reads from, and whether a restore moved it to its epoch's start.

    The first pass reads from the epoch's start, which is every write since the feed began.
    """
    finished = last_finished(session)
    if finished is None:
        return epoch_start(epoch), False
    if finished.epoch_id != epoch.id:
        return epoch_start(epoch), True
    return to_cursor(finished), False


def pass_reads(session: Session, passes: Sequence[Pass]) -> list[schemas.UpkeepPassRead]:
    """Each pass with its stamped writes and its owed findings counted, in one read of each."""
    ids = [upkeep.id for upkeep in passes]
    if not ids:
        return []
    stamps_of = {id_: [pass_stamp(id_)] for id_ in ids}
    for credited in session.scalars(select(Pass).where(Pass.credited_to_pass_id.in_(ids))):
        if credited.credited_to_pass_id is not None:
            stamps_of[credited.credited_to_pass_id].append(credited.stamp)
    writes = dict(
        session.execute(
            select(Change.job_run_id, func.count())
            .where(Change.job_run_id.in_(list(chain.from_iterable(stamps_of.values()))), a_write())
            .group_by(Change.job_run_id)
        ).all()
    )
    owed = dict(
        session.execute(
            select(Finding.briefed_pass_id, func.count())
            .where(Finding.briefed_pass_id.in_(ids), Finding.state == 'owed')
            .group_by(Finding.briefed_pass_id)
        ).all()
    )
    return [
        schemas.UpkeepPassRead(
            id=upkeep.id,
            state=upkeep.state,
            opened_by=upkeep.opened_by,
            opened_session=upkeep.opened_session,
            opened_ts=upkeep.opened_ts,
            lease_until_ts=upkeep.lease_until_ts,
            epoch=upkeep.epoch_id,
            from_cursor=str(from_cursor(upkeep)),
            to_cursor=str(to_cursor(upkeep)),
            restored=upkeep.restored,
            ended_ts=upkeep.ended_ts,
            ended_by=upkeep.ended_by,
            undone_ts=upkeep.undone_ts,
            undone_by=upkeep.undone_by,
            writes=sum(writes.get(stamp, 0) for stamp in stamps_of[upkeep.id]),
            owed=owed.get(upkeep.id, 0),
        )
        for upkeep in passes
    ]


def pass_read(session: Session, upkeep: Pass) -> schemas.UpkeepPassRead:
    return pass_reads(session, [upkeep])[0]


def finding_read(finding: Finding) -> schemas.UpkeepFinding:
    return schemas.UpkeepFinding(
        id=finding.id,
        key=finding.key,
        kind=finding.kind,
        numbers=list(finding.numbers),
        summary=finding.summary,
        detail=finding.detail,
        state=finding.state,
        found_pass=finding.found_pass_id,
        briefed_pass=finding.briefed_pass_id,
        settled_pass=finding.settled_pass_id,
        settled_ts=finding.settled_ts,
        note=finding.note,
    )


def refuse_unless_open(upkeep: Pass | None, pass_id: int | str, now: dt.datetime) -> Pass:
    """`upkeep` while it is open under a live lease, else 409 naming how it ended or when it lapsed."""
    if upkeep is None:
        raise refusal(f'no upkeep pass {pass_id}; `slate upkeep list` names each', 'upkeep_pass_unknown')
    if upkeep.state != 'open':
        raise refusal(
            f'pass {upkeep.id} ended {upkeep.state} by {upkeep.ended_by} at {moment(upkeep.ended_ts)}',
            'upkeep_pass_ended',
            state=upkeep.state,
        )
    if upkeep.lease_until_ts <= now:
        raise refusal(
            f'pass {upkeep.id} lapsed at {moment(upkeep.lease_until_ts)}: no stamped write renewed its lease, '
            'and the next `slate upkeep run` abandons it',
            'upkeep_pass_lapsed',
        )
    return upkeep


def refuse_another_client(upkeep: Pass, actor: str) -> None:
    if upkeep.opened_by != actor:
        raise refusal(f'pass {upkeep.id} was opened by {upkeep.opened_by}, so {actor} cannot write under it', 'upkeep_pass_not_yours')


def locked_pass(session: Session, pass_id: int) -> Pass | None:
    return session.scalars(select(Pass).where(Pass.id == pass_id).with_for_update().execution_options(populate_existing=True)).first()


def admit(session: Session, header: str, actor: str, now: dt.datetime) -> Pass:
    """The open pass a write's header names, its lease renewed, where the caller opened it. Every other answer is 409."""
    if not header.strip().isdigit():
        raise refusal(f'{header!r} is no upkeep pass id; `slate upkeep run` prints one', 'upkeep_pass_unknown')
    upkeep = refuse_unless_open(locked_pass(session, int(header)), header, now)
    refuse_another_client(upkeep, actor)
    upkeep.lease_until_ts = now + LEASE
    return upkeep


def renew(session: Session, pass_id: int, actor: str, now: dt.datetime) -> Pass:
    return admit(session, str(pass_id), actor, now)


def set_aside(session: Session, now: dt.datetime) -> set[int]:
    """Each record whose `due` finding two passes briefed and neither settled, for `SET_ASIDE_FOR` after the last."""
    query = (
        select(Finding.numbers)
        .join(Pass, Pass.id == Finding.briefed_pass_id)
        .where(
            Finding.kind == 'due',
            Finding.state == 'owed',
            Finding.found_pass_id != Finding.briefed_pass_id,
            Pass.opened_ts > now - SET_ASIDE_FOR,
        )
    )
    return {numbers[0] for numbers in session.scalars(query)}


def unscored_slots_a_claim_let_go(
    session: Session, records: Mapping[int, OpenRecord], unscored: Sequence[int], now: dt.datetime
) -> dict[int, dt.datetime]:
    """Each unscored slot whose claim stopped holding since the last finished pass opened, where no live claim holds it now.

    That pass may have been refused the slot's judgment while the claim held it. A claim on an issue
    counts for the issue's slot, as a change to it does. Every other claim event counts nothing.
    Each answers with when its latest claim stopped.
    """
    if not unscored:
        return {}
    stopped = models.Claim.stopped_holding_at(now)
    query = select(models.Claim.record_number, func.max(stopped)).where(stopped.is_not(None)).group_by(models.Claim.record_number)
    if (finished := last_finished(session)) is not None:
        query = query.where(stopped > finished.opened_ts)
    let_go = {
        records[number].slot_without_own_score: at for number, at in session.execute(query).all() if number in records and at is not None
    }
    candidates = [number for number in unscored if number in let_go]
    if not candidates:
        return {}
    held = holding_claims(session, now)
    return {number: let_go[number] for number in candidates if number not in held}


def pending(session: Session, now: dt.datetime, zone: str, settings: Settings) -> schemas.UpkeepPending:
    """What a pass would act on now. A live open pass reads as nothing to do, so a second runner starts no model."""
    epoch = current_epoch(session)
    start, _ = next_start(session, epoch)
    waiting_rows = select(func.count()).select_from(Change).where(in_epoch(epoch), after(start), Change.xact_id < watermark())
    changes = session.scalar(waiting_rows.where(counted_change())) or 0
    filings = session.scalar(waiting_rows.where(filed_change())) or 0
    rescorings = session.scalar(waiting_rows.where(rescoring_change())) or 0
    aside = set_aside(session, now)
    due = [row for row in due_checks(session, zone, settings.checks, None) if row.number not in aside]
    covered = session.scalars(
        select(Change)
        .where(in_epoch(epoch), after(start), Change.xact_id < watermark(), counted_change())
        .order_by(Change.xact_id, Change.id)
        .limit(BRIEF_CHANGES)
    ).all()
    changed = set().union(*records_of_rows(session, covered).values())
    records = scorable_records(session)
    unscored = unscored_slots(records, weights_in_force(session).unit)
    claims_ended = unscored_slots_a_claim_let_go(session, records, unscored, now)
    waiting_numbers = {row.number for row in due} | changed | set(claims_ended)
    since = min(chain((row.due_since for row in due), (row.changed_ts for row in covered), claims_ended.values()), default=None)
    held = open_pass_row(session)
    live = held is not None and held.lease_until_ts > now
    return schemas.UpkeepPending(
        waiting=not live and (len(waiting_numbers) >= WAITING_RECORDS or (since is not None and now - since >= LONGEST_WAIT)),
        waiting_records=len(waiting_numbers),
        waiting_since=since,
        changes=changes,
        filings=filings,
        due=len(due),
        claims_ended=len(claims_ended),
        unscored=len(unscored),
        pathless=len(unraised(session, 'missing_paths', pathless_issues(session), now)),
        pursuitless=len(unraised(session, 'no_pursuit', pursuitless_records(session), now)),
        rescorings=rescorings,
        open_pass=pass_read(session, held) if held is not None else None,
        from_cursor=str(start),
        watermark_age_seconds=watermark_age(session, now).total_seconds(),
    )


def open_pass(
    session: Session,
    actor: str,
    opened_session: str | None,
    now: dt.datetime,
    zone: str,
    settings: Settings,
    effects: WriteEffects,
    asked: schemas.UpkeepRun,
) -> schemas.UpkeepBrief:
    """Open the one pass, abandoning a lapsed one, and answer its brief. A live one answers 409 naming its holder.

    `asked` names how many more records each backlog lists past those a change touched.
    """
    epoch = current_epoch(session)
    held = open_pass_row(session, lock=True)
    if held is not None and held.lease_until_ts > now:
        raise refusal(
            f'pass {held.id} is open, held by {held.opened_by} until {moment(held.lease_until_ts)}', 'upkeep_pass_open', upkeep_pass=held.id
        )
    if held is not None:
        held.state, held.ended_ts, held.ended_by = 'abandoned', now, actor
        logger.warning('upkeep_pass_abandoned', upkeep_pass=held.id, lease_until=held.lease_until_ts.isoformat())
        effects.warn(
            WriteEffectCode.UPKEEP_PASS_ABANDONED,
            f'Abandoned pass {held.id}: its lease lapsed at {moment(held.lease_until_ts)}, and this pass counts its writes.',
        )
        session.flush()
    start, restored = next_start(session, epoch)
    covered = session.scalars(visible_rows(epoch, start).limit(BRIEF_CHANGES)).all()
    end = cursor_of(epoch, covered[-1]) if covered else start
    upkeep = Pass(
        opened_by=actor,
        opened_session=opened_session,
        lease_until_ts=now + LEASE,
        epoch_id=epoch.id,
        from_xact_id=start.xact,
        from_row_id=start.row,
        to_xact_id=end.xact,
        to_row_id=end.row,
        restored=restored,
    )
    session.add(upkeep)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise refusal('another pass opened at the same moment; `slate upkeep pending` names it', 'upkeep_pass_open') from None
    brief = assemble_brief(session, upkeep, now, zone, settings, asked)
    logger.info(
        'upkeep_pass_opened',
        upkeep_pass=upkeep.id,
        changes=brief.changes_read,
        owed=len(brief.owed),
        unscored=len(brief.unscored),
        unsized=len(brief.unsized),
        restored=restored,
    )
    return brief


# --- the brief


@dataclass
class Computed:
    """A finding as the brief computes it, before it is matched to one owed."""

    key: str
    kind: str
    numbers: list[int]
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)


def hash_of_sorted(values: Iterable[str]) -> str:
    return hashlib.sha256('\n'.join(sorted(values)).encode()).hexdigest()[:12]


def summarize_by_record(session: Session, rows: Sequence[Any], reached: dict[int, set[int]]) -> list[schemas.ChangedRecord]:
    grouped: dict[int | None, list[Any]] = defaultdict(list)
    for row in rows:
        numbers: set[int | None] = set(reached.get(row.id) or ()) or {None}
        for number in numbers:
            grouped[number].append(row)
    summaries = record_summaries(session, [number for number in grouped if number is not None])
    changed = []
    for number, written in sorted(grouped.items(), key=lambda pair: (pair[0] is None, pair[0] or 0)):
        summary = summaries.get(number) if number is not None else None
        changed.append(
            schemas.ChangedRecord(
                number=number,
                kind=summary.kind if summary else None,
                title=summary.title if summary else None,
                filed=any(row.operation == 'insert' and row.table_name in BRIEF_FIELDS for row in written),
                tables=sorted({row.table_name for row in written}),
                operations=sorted({row.operation for row in written}),
                fields=sorted(set(chain.from_iterable(row.changes for row in written if row.operation == 'update'))),
                writers=sorted({f'{row.actor}@{row.session_id}' if row.session_id else (row.actor or '') for row in written}),
                rows=len(written),
            )
        )
    return changed


def overlap_findings(session: Session, touched: set[int], issues: list[PathIssue], now: dt.datetime) -> list[Computed]:
    """Each pair of open issues sharing paths, one in a plan a change touched, the other in another plan or another holder's claim.

    A finding names the two issues rather than their plans. So the edge that settles it holds one
    issue, and every other issue of either plan stays ready.
    """
    plans = plans_of(issues)
    by_number = {issue.number: issue for issue in issues}
    asking = {number for number in touched if number in plans} | {
        issue.initiative for number in touched if (issue := by_number.get(number)) is not None and issue.initiative is not None
    }
    pairs: dict[tuple[int, int], list[str]] = {}
    for a, b, _ in plan_pairs(plans, sorted(asking)):
        for mine, theirs, paths in issue_pairs(plans[a], plans[b]):
            pairs[min(mine.number, theirs.number), max(mine.number, theirs.number)] = paths
    work = held_work(session, live_claims_on_every_record(session, now), issues)
    for number in sorted(asking):
        for overlap in overlaps_with_held(plans[number], set(work.plans) | {number}, work, {}):
            for mine, theirs, paths in issue_pairs(plans[number], [work.issues[overlap.number]]):
                pairs.setdefault((min(mine.number, theirs.number), max(mine.number, theirs.number)), paths)
    holding = holding_claims(session, now)
    return [issue_overlap(by_number[a], by_number[b], paths, holding) for (a, b), paths in sorted(pairs.items())]


def issue_overlap(first: PathIssue, second: PathIssue, paths: list[str], holding: Mapping[int, models.Claim]) -> Computed:
    """Two issues sharing paths, each with the claim that holds it, its own or its initiative's, as the pass's holds read it."""
    sides = [(issue, holding.get(issue.number)) for issue in (first, second)]
    return Computed(
        key=f'overlap:{first.number}:{second.number}:{hash_of_sorted(paths)}',
        kind='overlap',
        numbers=[first.number, second.number],
        summary=f'{" × ".join(overlap_side(issue, claim) for issue, claim in sides)} change {", ".join(paths)}',
        detail={
            'issues': [
                {
                    'number': issue.number,
                    'title': issue.title,
                    'initiative': issue.initiative,
                    'holder': None if claim is None else claim.holder,
                    'held_through': None if claim is None else claim.record_number,
                }
                for issue, claim in sides
            ],
            'paths': paths,
        },
    )


def overlap_side(issue: PathIssue, claim: models.Claim | None) -> str:
    named = f'issue {issue.number}' if issue.initiative is None else f'issue {issue.number} of initiative {issue.initiative}'
    if claim is None:
        return named
    through = '' if claim.record_number == issue.number else f' through the claim on {claim.record_number}'
    return f'{named}, held by {claim.holder}{through},'


def duplicate_findings(session: Session, touched: set[int]) -> list[Computed]:
    found: dict[str, Computed] = {}
    for number, matches in likely_duplicates_of_open(session, sorted(touched)).items():
        for match in matches:
            a, b = sorted((number, match.number))
            key = f'duplicate:{a}:{b}'
            found.setdefault(
                key, Computed(key, 'duplicate', [number, match.number], f'#{number} reads like #{match.number} {match.title!r}')
            )
    return list(found.values())


def named_numbers(text: str | None) -> set[int]:
    if not text:
        return set()
    named = {int(number) for number in NAMED_NUMBER.findall(text)}
    for listed in NAMED_ISSUES.findall(text):
        named.update(int(number) for number in re.findall(r'\d+', listed))
    return named


def missing_edge_findings(session: Session, touched: set[int]) -> list[Computed]:
    """Each open issue a touched issue names in its text, where no edge, parent or duplicate links the two."""
    issues = session.execute(
        select(
            models.Issue.id,
            models.Issue.number,
            models.Issue.title,
            models.Issue.description,
            models.Issue.acceptance,
            models.Issue.parent_id,
            models.Issue.duplicate_of_id,
        ).where(models.Issue.number.in_(sorted(touched)), is_open(Kind.ISSUE))
    ).all()
    named = {
        row.number: named_numbers(' '.join(filter(None, (row.title, row.description, row.acceptance)))) - {row.number} for row in issues
    }
    wanted = set().union(*named.values()) if named else set()
    if not wanted:
        return []
    open_named = {
        row.number: row
        for row in session.execute(
            select(models.Issue.id, models.Issue.number, models.Issue.title, models.Issue.parent_id).where(
                models.Issue.number.in_(sorted(wanted)), is_open(Kind.ISSUE)
            )
        )
    }
    ids = [row.id for row in issues] + [row.id for row in open_named.values()]
    edges = {
        frozenset(pair)
        for pair in session.execute(
            select(models.IssueDependency.issue_id, models.IssueDependency.depends_on_id).where(
                models.IssueDependency.issue_id.in_(ids) | models.IssueDependency.depends_on_id.in_(ids)
            )
        )
    }
    found = []
    for row in issues:
        for number in sorted(named[row.number]):
            other = open_named.get(number)
            if other is None or frozenset((row.id, other.id)) in edges:
                continue
            if other.id in (row.parent_id, row.duplicate_of_id) or other.parent_id == row.id:
                continue
            found.append(
                Computed(
                    f'missing_edge:{row.number}:{number}',
                    'missing_edge',
                    [row.number, number],
                    f'#{row.number} names #{number} {other.title!r} with no edge between them',
                )
            )
    return found


def cluster_findings(session: Session, issues: list[PathIssue]) -> list[Computed]:
    """Free issues that share paths on a repo and read alike, in groups of at least `CLUSTER_SIZE`, toward an initiative."""
    free = [issue for issue in issues if issue.initiative is None]
    if len(free) < CLUSTER_SIZE:
        return []
    stems = {record.number: record.stems for record in open_records(session)}
    parent = {issue.number: issue.number for issue in free}

    def root(number: int) -> int:
        while parent[number] != number:
            parent[number] = parent[parent[number]]
            number = parent[number]
        return number

    for index, issue in enumerate(free):
        for other in free[index + 1 :]:
            if (
                issue.repos.isdisjoint(other.repos)
                or len(stems.get(issue.number, frozenset()) & stems.get(other.number, frozenset())) < CLUSTER_SHARED_STEMS
            ):
                continue
            if shared_paths([issue], [other]):
                parent[root(issue.number)] = root(other.number)
    groups: dict[int, list[PathIssue]] = defaultdict(list)
    for issue in free:
        groups[root(issue.number)].append(issue)
    found = []
    for members in groups.values():
        if len(members) < CLUSTER_SIZE:
            continue
        numbers = sorted(issue.number for issue in members)
        shared = shared_paths(members, members)
        repos = sorted({path.split(':', 1)[0] for path in shared})
        listed_numbers = ', '.join(f'#{number}' for number in numbers)
        found.append(
            Computed(
                key=f'cluster:{",".join(str(number) for number in numbers)}',
                kind='cluster',
                numbers=numbers,
                summary=f'{listed_numbers} share paths in {", ".join(repos)} and read alike, in no initiative',
                detail={'repo': repos[0], 'repos': repos, 'paths': shared},
            )
        )
    return found


def due_key(number: int, because: str, last: schemas.LastCheck | None) -> str:
    return f'due:{number}:{because}:{last.checked_ts.isoformat() if last is not None else "never"}'


def ended_due_findings(session: Session, findings: Iterable[Finding]) -> set[int]:
    """The id of each `due` finding whose record is closed, checked since, or no longer incoming."""
    due = [finding for finding in findings if finding.kind == 'due']
    if not due:
        return set()
    checks = latest_checks(session, [finding.numbers[0] for finding in due])
    still_open = open_record_numbers(session)
    incoming = set(session.scalars(select(models.Issue.number).where(models.Issue.status == 'incoming')))
    ended = set()
    for finding in due:
        number, because = finding.numbers[0], finding.detail['due_because']
        checked_since = finding.key != due_key(number, because, checks.get(number))
        if number not in still_open or checked_since or (because == 'incoming' and number not in incoming):
            ended.add(finding.id)
    return ended


def due_findings(session: Session, zone: str, settings: Settings, aside: set[int]) -> list[Computed]:
    """Up to `DUE_BATCH` records due for a check, in the order they come due, leaving out those set aside."""
    due = [row for row in due_checks(session, zone, settings.checks, None) if row.number not in aside]
    found = []
    for row in due[:DUE_BATCH]:
        found.append(
            Computed(
                key=due_key(row.number, row.due_because, row.last_check),
                kind='due',
                numbers=[row.number],
                summary=f'#{row.number} {row.title!r} is due a check: {row.due_because}',
                detail=row.model_dump(mode='json'),
            )
        )
    return found


class TodayOrder:
    """Where today's order places each open record, measured once, and only where a backlog sorts by it."""

    def __init__(self, session: Session, now: dt.datetime, zone: str) -> None:
        self.session, self.now, self.zone = session, now, zone

    @cached_property
    def records(self) -> dict[int, OpenRecord]:
        return scorable_records(self.session)

    @cached_property
    def readiness(self) -> IssueReadiness:
        return measure_readiness(self.session, self.now, self.zone)

    def __call__(self, number: int) -> tuple:
        record = self.records.get(number)
        return today_order_key(self.readiness, record) if record is not None else (True, (), number)


@dataclass(frozen=True)
class RecordNaming:
    """An open issue or idea as a finding about its own fields names it. `repo` is an issue's first declared member's."""

    number: int
    title: str
    repo: str | None
    initiative: int | None
    kind: Kind = Kind.ISSUE


def issues_naming(session: Session, *where: ColumnElement[bool]) -> dict[int, RecordNaming]:
    rows = session.execute(
        select(models.Issue.number, models.Issue.title, FIRST_DECLARED_REPO, models.Initiative.number)
        .outerjoin(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
        .where(is_open(Kind.ISSUE), *where)
    )
    return {number: RecordNaming(number, title, repo, initiative) for number, title, repo, initiative in rows}


def pathless_issues(session: Session) -> dict[int, RecordNaming]:
    """Each open issue whose footprint names no path in any repo, or reaches no repo."""
    naming = exists().where(models.FootprintMember.issue_id == models.Issue.id, models.FootprintMember.paths != [])
    return issues_naming(session, ~naming)


def pursuitless_records(session: Session) -> dict[int, RecordNaming]:
    """Each open issue in no initiative and each idea, in no pursuit, where any pursuit is active to place it in.

    An issue in an initiative reads its initiative's pursuits, so only a free one is placed.
    """
    if session.scalar(select(models.Pursuit.id).where(models.Pursuit.status == 'active').limit(1)) is None:
        return {}
    members = select(models.RecordPursuit.record_number)
    found = issues_naming(session, models.Issue.initiative_id.is_(None), models.Issue.number.not_in(members))
    ideas = session.execute(select(models.Idea.number, models.Idea.title).where(models.Idea.number.not_in(members)))
    found |= {number: RecordNaming(number, title, None, None, Kind.IDEA) for number, title in ideas}
    return found


def unraised(session: Session, kind: str, numbers: Iterable[int], now: dt.datetime) -> list[int]:
    """Each number that no finding of `kind` named before and no live claim holds, in number order."""
    raised = set(session.scalars(select(Finding.key).where(Finding.kind == kind)))
    held = holding_claims(session, now)
    return sorted(number for number in numbers if f'{kind}:{number}' not in raised and number not in held)


def backlog(
    session: Session,
    kind: str,
    candidates: Mapping[int, RecordNaming],
    changed: set[int],
    due: set[int],
    asked: int,
    now: dt.datetime,
    order: TodayOrder,
) -> list[tuple[RecordNaming, str]]:
    """Each candidate a change touched, each one due a check, then today's order up to `asked` less the owed findings of `kind`.

    A due record gets its missing parts as the regular cycle checks it, so no backfill is needed to
    reach the whole backlog. Counting the owed ones keeps a pass whose agent settled none from
    piling more onto the next.
    """
    fresh = unraised(session, kind, candidates, now)
    listed = [(number, 'changed') for number in fresh if number in changed]
    listed += [(number, 'due') for number in fresh if number in due and number not in changed]
    owed = session.scalar(select(func.count()).select_from(Finding).where(Finding.kind == kind, Finding.state == 'owed')) or 0
    if (room := asked - owed) > 0:
        listed += [(number, 'asked') for number in sorted((n for n in fresh if n not in changed and n not in due), key=order)[:room]]
    return [(candidates[number], because) for number, because in listed]


def missing_paths_findings(
    session: Session, changed: set[int], due: set[int], asked: int, now: dt.datetime, order: TodayOrder
) -> list[Computed]:
    """Each open issue naming no paths, so the overlap check reads it. `detail.repo` is the checkout to read them from."""
    found = []
    for issue, because in backlog(session, 'missing_paths', pathless_issues(session), changed, due, asked, now, order):
        names = 'no paths' if issue.repo is not None else 'no repo and no paths'
        found.append(
            Computed(
                key=f'missing_paths:{issue.number}',
                kind='missing_paths',
                numbers=[issue.number],
                summary=f'#{issue.number} {issue.title!r} names {names}',
                detail={'repo': issue.repo, 'initiative': issue.initiative, 'listed_because': because},
            )
        )
    return found


def no_pursuit_findings(
    session: Session, changed: set[int], due: set[int], asked: int, now: dt.datetime, order: TodayOrder
) -> list[Computed]:
    """Each issue in no initiative and each idea, reaching no pursuit, so the focus factor reads it.

    `detail.kind` is the record's kind, which names the edit that places it.
    """
    found = []
    for record, because in backlog(session, 'no_pursuit', pursuitless_records(session), changed, due, asked, now, order):
        reaches = 'is an idea in no pursuit' if record.kind == Kind.IDEA else 'is in no initiative and reaches no pursuit'
        found.append(
            Computed(
                key=f'no_pursuit:{record.number}',
                kind='no_pursuit',
                numbers=[record.number],
                summary=f'#{record.number} {record.title!r} {reaches}',
                detail={'kind': record.kind.value, 'repo': record.repo, 'listed_because': because},
            )
        )
    return found


def persist_findings(
    session: Session, upkeep: Pass, computed: list[Computed], aside: set[int], now: dt.datetime
) -> tuple[list[Finding], list[Finding]]:
    """Match each computed finding to one owed by its key, and store each new one. Answer the new ones and those carried.

    A key settled before is not raised again, so a finding judged and left stays left. A `due` key is
    raised again, because computing it says its record is still due.
    """
    by_key = {finding.key: finding for finding in computed}
    existing = session.scalars(select(Finding).where(Finding.key.in_(list(by_key)))).all() if by_key else []
    owed = {finding.key: finding for finding in existing if finding.state == 'owed'}
    settled = {finding.key for finding in existing if finding.state != 'owed' and finding.kind != 'due'}
    new: list[Finding] = []
    for key, finding in by_key.items():
        if key in owed:
            carried = owed[key]
            carried.summary, carried.detail, carried.numbers = finding.summary, finding.detail, finding.numbers
            continue
        if key in settled:
            continue
        stored = Finding(
            key=key,
            kind=finding.kind,
            numbers=finding.numbers,
            summary=finding.summary,
            detail=finding.detail,
            found_pass_id=upkeep.id,
            briefed_pass_id=upkeep.id,
        )
        session.add(stored)
        new.append(stored)
    carried_over = [
        finding
        for finding in session.scalars(select(Finding).where(Finding.state == 'owed').order_by(Finding.id))
        if finding.kind != 'due' or finding.numbers[0] not in aside
    ]
    for carried_finding in carried_over:
        carried_finding.briefed_pass_id = upkeep.id
    session.flush()
    return new, [carried_finding for carried_finding in carried_over if carried_finding.found_pass_id != upkeep.id]


def own_rows(session: Session, numbers: set[int]) -> dict[tuple[str, str], int]:
    """Each record's own row in its kind's table, and each issue's footprint member rows, as the trail keys them, with its number."""
    rows: dict[tuple[str, str], int] = {}
    for table, model in KIND_TABLES.items():
        for id_, number in session.execute(select(model.id, model.number).where(model.number.in_(sorted(numbers)))):
            rows[(table, str(id_))] = number
    table = models.FootprintMember.__tablename__
    members = (
        select(models.FootprintMember.issue_id, models.FootprintMember.repo, models.Issue.number)
        .join(models.Issue, models.Issue.id == models.FootprintMember.issue_id)
        .where(models.Issue.number.in_(sorted(numbers)))
    )
    for member in session.execute(members).mappings():
        rows[(table, trail_key(table, member))] = member['number']
    return rows


def person_holds(session: Session, touched: set[int]) -> list[schemas.HeldField]:
    rows = own_rows(session, touched)
    held = []
    for key, fields in held_fields(session, rows).items():
        for hold in fields.values():
            held.append(
                schemas.HeldField(
                    number=rows[key],
                    table=hold.table,
                    field=hold.field,
                    written_by=hold.written_by,
                    written_ts=hold.written_ts,
                    by_undo=hold.by_undo,
                )
            )
    return sorted(held, key=lambda hold: (hold.number, hold.field))


def claim_holds(session: Session, numbers: Iterable[int], now: dt.datetime) -> list[schemas.HeldRecord]:
    holding = holding_claims(session, now)
    records = []
    for number in sorted(set(numbers)):
        if (claim := holding.get(number)) is not None:
            through = None if claim.record_number == number else claim.record_number
            records.append(schemas.HeldRecord(number=number, holder=claim.holder, expires_ts=claim.expires_ts, through=through))
    return records


def range_rows(session: Session, upkeep: Pass) -> Sequence[Any]:
    epoch = session.get_one(models.FeedEpoch, upkeep.epoch_id)
    return session.scalars(
        select(Change)
        .where(in_epoch(epoch), after(from_cursor(upkeep)), up_to(to_cursor(upkeep)), counted_change())
        .order_by(Change.xact_id, Change.id)
    ).all()


def open_record_numbers(session: Session) -> set[int]:
    issues = session.scalars(select(models.Issue.number).where(is_open(Kind.ISSUE)))
    initiatives = session.scalars(select(models.Initiative.number).where(is_open(Kind.INITIATIVE)))
    return {*issues, *initiatives}


def unscored_to_judge(session: Session, touched: set[int], asked: int, now: dt.datetime, order: TodayOrder) -> list[dict[str, Any]]:
    """Each unscored slot a change touched, then each a claim let go, then up to `asked` more, head of today's order first.

    A change to an unpinned issue inside an active initiative touches the initiative's slot.
    """
    records = order.records
    unscored = unscored_slots(records, weights_in_force(session).unit)
    slots = {records[number].slot_without_own_score for number in touched if number in records}
    changed = [number for number in unscored if number in slots]
    let_go = [number for number in unscored_slots_a_claim_let_go(session, records, unscored, now) if number not in slots]
    listed = [{'number': number, 'listed_because': 'changed'} for number in changed]
    listed += [{'number': number, 'listed_because': 'claim_ended'} for number in let_go]
    if asked:
        rest = sorted(set(unscored) - set(changed) - set(let_go), key=order)
        listed += [{'number': number, 'listed_because': 'asked'} for number in rest[:asked]]
    return listed


def ideas_to_size(session: Session, now: dt.datetime, order: TodayOrder) -> list[dict[str, Any]]:
    """Each idea due a size that no other holder's live claim holds: those whose description changed, then those never sized.

    Each part is in today's order, up to `IDEAS_SIZED_PER_PASS`. The list reads the ideas' state
    rather than the pass's changes, so an idea a pass left unsized heads the next pass's list again.
    """
    held = holding_claims(session, now)
    due = {number: because for number, because in ideas_due_a_size(session).items() if number not in held}
    listed = sorted(due, key=lambda number: (due[number] != 'description_changed', order(number)))
    return [{'number': number, 'listed_because': due[number]} for number in listed[:IDEAS_SIZED_PER_PASS]]


def unsized_reads(session: Session, listed: Sequence[dict[str, Any]]) -> list[schemas.UnsizedIdea]:
    numbers = [entry['number'] for entry in listed]
    ideas = {idea.number: idea for idea in session.scalars(select(models.Idea).where(models.Idea.number.in_(numbers)))}
    reads = []
    for entry in listed:
        idea = ideas.get(entry['number'])
        size = size_view(idea) if idea is not None else None
        title = idea.title if idea is not None else None
        sized = size is not None and size.current
        reads.append(schemas.UnsizedIdea(number=entry['number'], title=title, listed_because=entry['listed_because'], sized=sized))
    return reads


def today_order_key(readiness: IssueReadiness, record: OpenRecord) -> tuple:
    """Where today's order places a slot, so the backfill judges the head of it first. A slot the order skips goes last."""
    key = readiness.queue_key.get(record.issue_id) if record.issue_id is not None else readiness.slot_key_by_number.get(record.number)
    return (key is None, key or (), record.number)


def unscored_reads(session: Session, listed: Sequence[dict[str, Any]]) -> list[schemas.UnscoredSlot]:
    numbers = [entry['number'] for entry in listed]
    summaries = record_summaries(session, numbers)
    unit = weights_in_force(session).unit
    judged = set(
        session.scalars(
            select(models.Record.number).where(
                models.Record.number.in_(numbers), models.Record.benefit_per_week.is_not(None), models.Record.benefit_unit == unit
            )
        )
    )
    return [
        schemas.UnscoredSlot(
            number=entry['number'],
            kind=summaries[entry['number']].kind if entry['number'] in summaries else 'gone',
            title=summaries[entry['number']].title if entry['number'] in summaries else None,
            listed_because=entry['listed_because'],
            judged=entry['number'] in judged,
        )
        for entry in listed
    ]


def assemble_brief(
    session: Session, upkeep: Pass, now: dt.datetime, zone: str, settings: Settings, asked: schemas.UpkeepRun
) -> schemas.UpkeepBrief:
    """What the agent reads: the changes in the pass's range, each finding to judge, each slot to score, and what upkeep may not write.

    A restored pass reads every open record as touched. It raises the two backlog kinds only where
    a change reached the record, or where the record is due a check, so a restore does not raise
    one for every open issue.
    """
    rows = range_rows(session, upkeep)
    reached = records_of_rows(session, rows)
    changed = set().union(*reached.values()) if reached else set()
    touched = changed | open_record_numbers(session) if upkeep.restored else changed
    issues = open_issues_naming_paths(session)
    order = TodayOrder(session, now, zone)
    aside = set_aside(session, now)
    due = due_findings(session, zone, settings, aside)
    rechecked = {number for finding in due for number in finding.numbers}
    computed = [
        *overlap_findings(session, touched, issues, now),
        *duplicate_findings(session, touched),
        *missing_edge_findings(session, touched),
        *cluster_findings(session, issues),
        *due,
        *missing_paths_findings(session, changed, rechecked, asked.pathless, now, order),
        *no_pursuit_findings(session, changed, rechecked, asked.pursuitless, now, order),
    ]
    new, carried = persist_findings(session, upkeep, computed, aside, now)
    held_by_person = person_holds(session, touched)
    held_by_claim = claim_holds(session, touched | set(chain.from_iterable(finding.numbers for finding in carried)), now)
    upkeep.summary = {
        'held_by_person': [hold.model_dump(mode='json') for hold in held_by_person],
        'held_by_claim': [hold.model_dump(mode='json') for hold in held_by_claim],
        'unscored': unscored_to_judge(session, touched, asked.unscored, now, order),
        'unsized': ideas_to_size(session, now, order),
    }
    session.flush()
    return compose_brief(session, upkeep, rows, reached, new, carried, now)


def brief(session: Session, pass_id: int, now: dt.datetime, zone: str, settings: Settings) -> schemas.UpkeepBrief:
    """An open pass's brief read again. It stores nothing new, since its findings were stored at open."""
    upkeep = refuse_unless_open(session.get(Pass, pass_id), pass_id, now)
    rows = range_rows(session, upkeep)
    findings = session.scalars(select(Finding).where(Finding.briefed_pass_id == upkeep.id).order_by(Finding.id)).all()
    new = [finding for finding in findings if finding.found_pass_id == upkeep.id]
    carried = [finding for finding in findings if finding.found_pass_id != upkeep.id]
    return compose_brief(session, upkeep, rows, records_of_rows(session, rows), new, carried, now)


def pursuits_to_place_in(session: Session, findings: Iterable[Finding]) -> list[schemas.ActivePursuit]:
    """Each active pursuit where a `no_pursuit` finding needs one chosen, so the agent places the issue without another read."""
    if not any(finding.kind == 'no_pursuit' for finding in findings):
        return []
    active = session.scalars(select(models.Pursuit).where(models.Pursuit.status == 'active').order_by(models.Pursuit.number))
    return [schemas.ActivePursuit(number=pursuit.number, name=pursuit.name, summary=pursuit.summary) for pursuit in active]


def finding_record_query(kind: Kind, numbers: list[int]) -> Select[int, str, str, str | None, str | None, str | None, int | None]:
    """Each numbered record of `kind` in the columns a `FindingRecord` reads, which every kind's select shares for one union."""
    no_text, no_number = cast(null(), Text), cast(null(), BigInteger)
    named = literal(kind.value, Text)
    match kind:
        case Kind.ISSUE:
            parent = aliased(models.Initiative)
            return (
                select(
                    models.Issue.number, named, models.Issue.title, models.Issue.status, no_text, models.Issue.description, parent.number
                )
                .outerjoin(parent, parent.id == models.Issue.initiative_id)
                .where(models.Issue.number.in_(numbers))
            )
        case Kind.INITIATIVE:
            i = models.Initiative
            return select(i.number, named, i.name, i.status, i.summary, i.description, no_number).where(i.number.in_(numbers))
        case Kind.IDEA:
            return select(models.Idea.number, named, models.Idea.title, no_text, no_text, models.Idea.description, no_number).where(
                models.Idea.number.in_(numbers)
            )
        case Kind.PURSUIT:
            p = models.Pursuit
            return select(p.number, named, p.name, p.status, p.summary, p.description, no_number).where(p.number.in_(numbers))
    raise ValueError(f'a finding names no record of kind {kind}')


def finding_records(session: Session, numbers: Iterable[int]) -> tuple[list[schemas.FindingRecord], list[int]]:
    """Each record that `numbers` names, read in one statement across every kind, and each number that holds no record."""
    wanted = sorted(set(numbers))
    if not wanted:
        return [], []
    rows = session.execute(union_all(*(finding_record_query(kind, wanted) for kind in Kind))).all()
    records = sorted(
        (
            schemas.FindingRecord(
                number=number, kind=kind, title=title, status=state, summary=summary, description=description, initiative=initiative
            )
            for number, kind, title, state, summary, description, initiative in rows
        ),
        key=lambda record: record.number,
    )
    held = {record.number for record in records}
    return records, [number for number in wanted if number not in held]


def compose_brief(
    session: Session,
    upkeep: Pass,
    rows: Sequence[Any],
    reached: dict[int, set[int]],
    new: Sequence[Finding],
    carried: Sequence[Finding],
    now: dt.datetime,
) -> schemas.UpkeepBrief:
    """The brief from its parts: the pass's rows, its new findings in the order of their kinds, those carried, and the records they name."""
    held = upkeep.summary or {}
    records, missing = finding_records(session, chain.from_iterable(finding.numbers for finding in chain(carried, new)))
    epoch = session.get_one(models.FeedEpoch, upkeep.epoch_id)
    more = session.scalar(
        select(func.count())
        .select_from(Change)
        .where(in_epoch(epoch), after(to_cursor(upkeep)), Change.xact_id < watermark(), counted_change())
    )
    return schemas.UpkeepBrief(
        upkeep_pass=pass_read(session, upkeep),
        changes_read=len(rows),
        changes=summarize_by_record(session, rows, reached),
        owed=[finding_read(finding) for finding in carried],
        findings=[finding_read(finding) for finding in sorted(new, key=lambda finding: (FINDING_KINDS.index(finding.kind), finding.id))],
        finding_records=records,
        finding_records_missing=missing,
        pursuits=pursuits_to_place_in(session, chain(carried, new)),
        held_by_person=[schemas.HeldField.model_validate(hold) for hold in held.get('held_by_person', [])],
        held_by_claim=[schemas.HeldRecord.model_validate(hold) for hold in held.get('held_by_claim', [])],
        unscored=unscored_reads(session, held.get('unscored', [])),
        unsized=unsized_reads(session, held.get('unsized', [])),
        cost_unit=weights_in_force(session).unit,
        watermark_age_seconds=watermark_age(session, now).total_seconds(),
        more_waiting=more or 0,
    )


# --- leave, finish, show and list


def leave(session: Session, pass_id: int, actor: str, finding_ids: list[int], note: str | None, now: dt.datetime) -> list[Finding]:
    """Settle each named finding as judged and left, under the open pass its caller opened."""
    upkeep = admit(session, str(pass_id), actor, now)
    findings = {finding.id: finding for finding in session.scalars(select(Finding).where(Finding.id.in_(finding_ids)).with_for_update())}
    if missing := sorted(set(finding_ids) - set(findings)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f'no finding {", ".join(str(id_) for id_ in missing)}')
    for finding in findings.values():
        if finding.state != 'owed':
            raise refusal(
                f'finding {finding.id} is already settled as {finding.state} by pass {finding.settled_pass_id}', 'finding_settled'
            )
    for finding in findings.values():
        if finding.kind == 'due':
            number = finding.numbers[0]
            raise refusal(
                f'finding {finding.id} asks for a check of #{number}: record one with `slate checks add {number}`, or accept or close it',
                'upkeep_due_finding_needs_a_check',
            )
    for finding in findings.values():
        finding.state, finding.settled_pass_id, finding.settled_ts, finding.note = 'left', upkeep.id, now, note
    session.flush()
    return [findings[id_] for id_ in finding_ids]


def credit_abandoned(session: Session, upkeep: Pass) -> None:
    """Credit `upkeep` with each pass abandoned since the last finished one. Its finish counts their writes, and its undo reverses them."""
    finished = last_finished(session)
    abandoned = session.scalars(
        select(Pass).where(
            Pass.state == 'abandoned',
            Pass.credited_to_pass_id.is_(None),
            Pass.id < upkeep.id,
            Pass.id > (finished.id if finished is not None else 0),
        )
    ).all()
    for credited in abandoned:
        credited.credited_to_pass_id = upkeep.id


def pass_stamps(session: Session, upkeep: Pass) -> list[str]:
    """The pass's stamp, and the stamp of each abandoned pass that its finish credited."""
    credited = session.scalars(select(Pass.id).where(Pass.credited_to_pass_id == upkeep.id).order_by(Pass.id)).all()
    return [upkeep.stamp, *(pass_stamp(id_) for id_ in credited)]


def stamped_rows(session: Session, stamps: list[str]) -> Sequence[Any]:
    return session.scalars(select(Change).where(Change.job_run_id.in_(stamps), a_write()).order_by(Change.id)).all()


def finish(session: Session, pass_id: int, actor: str, now: dt.datetime, zone: str) -> schemas.UpkeepSummary:
    """Settle each owed finding, end the pass `finished`, move the cursor to its end, and place each slot.

    A `due` finding settles once its record is no longer due, whoever wrote it. Any other settles on
    a stamped write that reached one of its records.

    Placing writes `placed_score` on each open record whose effective score moved past the replace
    threshold, stamped with the pass, in its transaction. A judgment or a placement alone settles no
    finding. Before placing, each open record holding no estimate gains its first, so the placement
    reads it.
    """
    upkeep = refuse_unless_open(locked_pass(session, pass_id), pass_id, now)
    refuse_another_client(upkeep, actor)
    credit_abandoned(session, upkeep)
    session.flush()
    rows = stamped_rows(session, pass_stamps(session, upkeep))
    reached = records_of_rows(session, rows)
    written = set().union(*(reached[row.id] for row in rows if settles_findings(row)))
    written_for = {kind: set().union(*(reached[row.id] for row in rows if settles(row))) for kind, settles in SETTLED_ONLY_BY.items()}
    owed = session.scalars(select(Finding).where(Finding.state == 'owed').with_for_update()).all()
    ended = ended_due_findings(session, owed)
    for finding in owed:
        reached_by = written_for.get(finding.kind, written) & set(finding.numbers)
        if finding.id in ended if finding.kind == 'due' else reached_by:
            finding.state, finding.settled_pass_id, finding.settled_ts = 'written', upkeep.id, now
    upkeep.state, upkeep.ended_ts, upkeep.ended_by = 'finished', now, actor
    session.flush()
    estimated = write_missing_estimates(session)
    with writes_stamped(session, upkeep.stamp):
        placed = place(session, score_all(session, now, zone), now)
    upkeep.summary = {
        **(upkeep.summary or {}),
        'placed': [{'number': p.number, 'placed_from': p.placed_from, 'placed_at': p.placed_at} for p in placed],
        'estimated': estimated,
    }
    summary = summarize_pass(session, upkeep, rows, reached)
    upkeep.summary = {**upkeep.summary, 'changes_read': summary.changes_read, 'writes': len(summary.writes)}
    session.flush()
    logger.info(
        'upkeep_pass_finished',
        upkeep_pass=upkeep.id,
        writes=len(rows),
        owed=len(summary.owed),
        placed=len(placed),
        estimated=len(estimated),
    )
    return summary


def write_line(row: Any, numbers: list[int], titles: dict[int, str]) -> schemas.UpkeepLine | None:
    """One stamped write as a person reads it in the notification."""
    number = numbers[0] if numbers else None
    changes = row.changes
    if row.table_name == models.Issue.__tablename__ and row.operation == 'update':
        status_change = changes.get('status') or {}
        if status_change.get('old') == 'incoming' and 'initiative_id' not in changes:
            return schemas.UpkeepLine(label='placed', text=f'{number} accepted')
        if status_change.get('old') == 'incoming':
            return schemas.UpkeepLine(label='placed', text=f'{number} accepted into an initiative')
        if 'duplicate_of_id' in changes:
            return schemas.UpkeepLine(label='duplicate', text=f'{number} → {numbers[1] if len(numbers) > 1 else "?"}')
        if 'initiative_id' in changes:
            return schemas.UpkeepLine(label='placed', text=f'{number} moved to another initiative')
        fields = ', '.join(sorted(set(changes) - TOUCHED_FIELDS))
        return schemas.UpkeepLine(label='edited', text=f'{number} {fields}') if fields else None
    if row.table_name == models.FootprintMember.__tablename__:
        repo = key_parts(row.table_name, row.record_id).get('repo')
        edit = {'insert': f'{repo} joined its footprint', 'delete': f'{repo} left its footprint'}.get(row.operation, f'paths in {repo}')
        return schemas.UpkeepLine(label='edited', text=f'{number} {edit}')
    if row.table_name == models.IssueDependency.__tablename__ and len(numbers) == 2:
        dependent, depended = numbers
        holds = (changes.get('holds') or {}).get('new') or (changes.get('holds') or {}).get('old')
        merge = ', holding its merge' if holds == 'merge' else ''
        verb = 'waits on' if row.operation == 'insert' else 'no longer waits on'
        return schemas.UpkeepLine(label='edge', text=f'{dependent} {verb} {depended}{merge}')
    if row.table_name == models.RecordCheck.__tablename__ and row.operation == 'insert':
        verdict = (changes.get('verdict') or {}).get('new')
        return schemas.UpkeepLine(label='checked', text=f'{number} {verdict}')
    if row.table_name == models.RecordPursuit.__tablename__ and row.operation == 'insert':
        member = changes['record_number']['new']
        pursuit = next((reached for reached in numbers if reached != member), None)
        return schemas.UpkeepLine(label='pursuit', text=f'{member} placed in pursuit {pursuit}')
    if row.table_name == models.InitiativeFold.__tablename__ and row.operation == 'insert':
        return schemas.UpkeepLine(label='fold', text=f'{changes["number"]["new"]} into {changes["into_number"]["new"]}')
    if row.table_name == models.Initiative.__tablename__ and row.operation == 'insert':
        return schemas.UpkeepLine(label='initiative', text=f'{number} {titles.get(number or 0, "")!r} created')
    if row.table_name == models.Record.__tablename__ and row.operation == 'update' and 'benefit_per_week' in changes:
        benefit = (changes.get('benefit_per_week') or {}).get('new')
        reason = (changes.get('benefit_reason') or {}).get('new') or ''
        return schemas.UpkeepLine(
            label='judged', text=f'{number} {benefit:g} per week: {reason}' if benefit is not None else f'{number} benefit cleared'
        )
    if row.table_name == models.Idea.__tablename__ and row.operation == 'update' and set(changes) & JUDGMENT_FIELDS[row.table_name]:
        issues = (changes.get('size_issues') or {}).get('new')
        reason = (changes.get('size_reason') or {}).get('new')
        size = f'{issues} issue{"" if issues == 1 else "s"}' if issues is not None else 'kept at its size for its new description'
        return schemas.UpkeepLine(label='sized', text=f'{number} {size}: {reason}' if reason else f'{number} {size}')
    if row.table_name in (models.Record.__tablename__, models.RecordRedirect.__tablename__, models.Document.__tablename__):
        return None
    return None


def dependency_numbers(session: Session, row: Any, reached: set[int]) -> list[int]:
    """An edge's two numbers in its own order, the dependent first; any other row's reached numbers."""
    if row.table_name != models.IssueDependency.__tablename__:
        if row.table_name == models.Issue.__tablename__ and 'duplicate_of_id' in row.changes:
            target = (row.changes['duplicate_of_id'] or {}).get('new')
            own = sorted(reached)
            if target is not None and (number := session.scalar(select(models.Issue.number).where(models.Issue.id == UUID(target)))):
                return [*own, number]
            return own
        return sorted(reached)
    ids = [UUID(part) for part in row.record_id.split(',')]
    by_id = dict(session.execute(select(models.Issue.id, models.Issue.number).where(models.Issue.id.in_(ids))).all())
    return [by_id[id_] for id_ in ids if id_ in by_id]


def summarize_pass(session: Session, upkeep: Pass, rows: Sequence[Any], reached: dict[int, set[int]]) -> schemas.UpkeepSummary:
    findings = session.scalars(
        select(Finding)
        .where(or_(Finding.settled_pass_id == upkeep.id, and_(Finding.state == 'owed', Finding.briefed_pass_id == upkeep.id)))
        .order_by(Finding.id)
    ).all()
    titles = {
        number: summary.title for number, summary in record_summaries(session, set().union(*reached.values()) if reached else set()).items()
    }
    writes, lines = [], []
    for row in rows:
        numbers = dependency_numbers(session, row, reached.get(row.id, set()))
        writes.append(
            schemas.UpkeepWrite(
                number=numbers[0] if numbers else None,
                table=row.table_name,
                operation=row.operation,
                fields=sorted(row.changes),
                changed_ts=row.changed_ts,
            )
        )
        if (line := write_line(row, numbers, titles)) is not None:
            lines.append(line)
    for finding in findings:
        if finding.kind == 'overlap' and finding.found_pass_id == upkeep.id:
            lines.append(schemas.UpkeepLine(label='overlap', text=finding.summary))
    held = upkeep.summary or {}
    placed = [schemas.PlacedSlot.model_validate(slot) for slot in held.get('placed', [])]
    if placed:
        lines.append(schemas.UpkeepLine(label='placed', text=f'{len(placed)} slots moved past the replace threshold'))
    if estimated := held.get('estimated'):
        lines.append(schemas.UpkeepLine(label='estimated', text=f'{len(estimated)} open records gained a missing estimate'))
    for hold in held.get('held_by_person', []):
        lines.append(schemas.UpkeepLine(label='held', text=f'{hold["number"]} {hold["field"]}, changed back by a person, left alone'))
    for hold in held.get('held_by_claim', []):
        lines.append(schemas.UpkeepLine(label='claimed', text=f'{hold["number"]} held by a live claim, its findings owed'))
    epoch = session.get_one(models.FeedEpoch, upkeep.epoch_id)
    changes_read = session.scalar(
        select(func.count())
        .select_from(Change)
        .where(in_epoch(epoch), after(from_cursor(upkeep)), up_to(to_cursor(upkeep)), counted_change())
    )
    return schemas.UpkeepSummary(
        upkeep_pass=pass_read(session, upkeep),
        changes_read=changes_read or 0,
        writes=writes,
        placed=placed,
        written=[finding_read(finding) for finding in findings if finding.state == 'written'],
        left=[finding_read(finding) for finding in findings if finding.state == 'left'],
        owed=[finding_read(finding) for finding in findings if finding.state == 'owed'],
        lines=lines,
        undo=f'slate upkeep undo {upkeep.id}',
    )


def show(session: Session, pass_id: int) -> schemas.UpkeepPassShown:
    upkeep = session.get(Pass, pass_id)
    if upkeep is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f'no upkeep pass {pass_id}; `slate upkeep list` names each')
    rows = stamped_rows(session, pass_stamps(session, upkeep))
    summary = summarize_pass(session, upkeep, rows, records_of_rows(session, rows))
    findings = session.scalars(
        select(Finding)
        .where(or_(Finding.found_pass_id == upkeep.id, Finding.briefed_pass_id == upkeep.id, Finding.settled_pass_id == upkeep.id))
        .order_by(Finding.id)
    ).all()
    return schemas.UpkeepPassShown(summary=summary, findings=[finding_read(finding) for finding in findings])


def latest_pass(session: Session) -> Pass | None:
    return session.scalars(select(Pass).order_by(Pass.id.desc()).limit(1)).first()


def list_passes(session: Session, limit: int) -> list[schemas.UpkeepPassRead]:
    return pass_reads(session, session.scalars(select(Pass).order_by(Pass.id.desc()).limit(limit)).all())
