"""A pursuit's roadmap: its members in phases, set whole under the version it read, and read with where each record stands.

A roadmap entry is a membership with a phase, so a completed or dropped pursuit refuses a new
entry as it refuses a new member, and an issue joining an initiative takes its place with its
pursuits. A record sits in at most one roadmap. A set names the version it read, so two writers
setting the same roadmap never drop each other's phases. `docs/records.md` says why the roadmap
lives on the membership rather than in a document or a table of its own.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Sequence
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.record import Kind
from slate.models.record_lifecycle import COMPLETED
from slate.models.worklog import WORKLOG_STEPS
from slate.models.worklog import StepName
from slate.services.claim_views import live_claims
from slate.services.open_records import status_is_open
from slate.services.record_checks import CHECKED_KINDS
from slate.services.record_checks import request_check
from slate.services.record_lookup import resolve_record
from slate.services.record_pursuits import refuse_closed_pursuit
from slate.services.record_pursuits import roadmap_places
from slate.services.record_steps import checked_steps
from slate.services.record_summaries import record_summaries
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects


def placed_phases(request: schemas.PursuitRoadmapWrite) -> dict[int, int]:
    """Each record the set names, by number, and the position of its phase. A record named twice is refused."""
    placed: dict[int, int] = {}
    for position, phase in enumerate(request.phases, start=1):
        for number in phase.records:
            if number in placed:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f'#{number} is named in phase {placed[number]} and phase {position}. A record sits in one phase.',
                )
            placed[number] = position
    return placed


def locked_members(session: Session, numbers: Collection[int]) -> dict[int, models.Record]:
    """Each named record's `records` row, locked `FOR UPDATE` in number order, so a set and a fold over one record take turns.

    A number naming no record answers 404, and one that a fold retired answers 409 naming its target.
    """
    query = select(models.Record).where(models.Record.number.in_(sorted(numbers))).order_by(models.Record.number).with_for_update()
    found = {record.number: record for record in session.scalars(query.execution_options(populate_existing=True))}
    for number in sorted(set(numbers) - found.keys()):
        resolve_record(session, number)
    return found


def refuse_non_members(session: Session, records: Collection[models.Record]) -> None:
    """A roadmap takes the members a pursuit takes: an idea, an initiative or an issue in no initiative."""
    for record in sorted(records, key=lambda record: record.number):
        if record.kind == Kind.PURSUIT:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f'#{record.number} is a pursuit. A roadmap takes ideas, initiatives and issues in no initiative.',
            )
    issues = [record.number for record in records if record.kind == Kind.ISSUE]
    if not issues:
        return
    query = (
        select(models.Issue.number, models.Initiative.number, models.Initiative.name)
        .join(models.Initiative, models.Initiative.id == models.Issue.initiative_id)
        .where(models.Issue.number.in_(issues))
        .order_by(models.Issue.number)
    )
    if inside := session.execute(query).first():
        issue, initiative, name = inside
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f'#{issue} is an issue in initiative #{initiative} {name}, so it moves with that initiative. Name #{initiative}.',
        )


def refuse_held_elsewhere(session: Session, pursuit: models.Pursuit, numbers: Collection[int]) -> None:
    """A record sits in one roadmap, so a set naming one that another roadmap holds answers 409 naming each such pursuit."""
    elsewhere = {number: place for number, place in roadmap_places(session, numbers).items() if place.pursuit_id != pursuit.id}
    if elsewhere:
        held = ' '.join(f'#{number} sits in {place.named()}.' for number, place in sorted(elsewhere.items()))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'{held} A record sits in one roadmap, so set that roadmap without it first.',
        )


def held_roadmap(session: Session, pursuit_id: UUID) -> list[tuple[str, frozenset[int]]]:
    """The roadmap as it stands: each phase's condition and the records in it, in the order the phases run."""
    phases = session.execute(
        select(models.PursuitPhase.position, models.PursuitPhase.ends_when)
        .where(models.PursuitPhase.pursuit_id == pursuit_id)
        .order_by(models.PursuitPhase.position)
    ).all()
    entries: dict[int, set[int]] = defaultdict(set)
    query = select(models.RecordPursuit.roadmap_phase, models.RecordPursuit.record_number).where(
        models.RecordPursuit.pursuit_id == pursuit_id, models.RecordPursuit.roadmap_phase.is_not(None)
    )
    for position, number in session.execute(query):
        if position is not None:
            entries[position].add(number)
    return [(ends_when, frozenset(entries[position])) for position, ends_when in phases]


def set_roadmap(session: Session, pursuit: models.Pursuit, request: schemas.PursuitRoadmapWrite, actor: str, effects: WriteEffects) -> None:
    """Apply the roadmap whole in place of the one at `request.version`, then move the version on.

    The pursuit's row is locked first, so two sets naming one version take turns and the second
    answers 409. A set naming an older version changes nothing and answers as applied where the
    roadmap already reads as it asks, so a send repeated after its answer was lost reads as the one
    that applied. Each phase that stays keeps its row and history, as does each membership. A record
    the set newly places in the roadmap is marked to be checked next where it is an issue or an
    initiative, because an idea holds no work yet to check.
    """
    locked = session.scalar(
        select(models.Pursuit).where(models.Pursuit.id == pursuit.id).with_for_update().execution_options(populate_existing=True)
    )
    assert locked is not None
    if locked.roadmap_version != request.version:
        if held_roadmap(session, locked.id) == [(phase.ends_when, frozenset(phase.records)) for phase in request.phases]:
            return
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f'The roadmap of pursuit #{locked.number} is at version {locked.roadmap_version}, and this set read version '
                f'{request.version}. Read it with `slate pursuits roadmap show {locked.number}`, then set it again.'
            ),
        )
    placed = placed_phases(request)
    records = locked_members(session, placed)
    refuse_non_members(session, records.values())
    refuse_held_elsewhere(session, locked, placed)
    memberships = {
        row.record_number: row for row in session.scalars(select(models.RecordPursuit).where(models.RecordPursuit.pursuit_id == locked.id))
    }
    joining = sorted(number for number in placed if (row := memberships.get(number)) is None or row.roadmap_phase is None)
    if joining:
        refuse_closed_pursuit(locked)

    phases = {
        phase.position: phase for phase in session.scalars(select(models.PursuitPhase).where(models.PursuitPhase.pursuit_id == locked.id))
    }
    for position, phase in enumerate(request.phases, start=1):
        if (held := phases.get(position)) is None:
            session.add(models.PursuitPhase(pursuit_id=locked.id, position=position, ends_when=phase.ends_when))
        elif held.ends_when != phase.ends_when:
            held.ends_when = phase.ends_when
    session.flush()

    for number, row in sorted(memberships.items()):
        if row.roadmap_phase is not None and number not in placed:
            row.roadmap_phase = None
            effects.did(
                WriteEffectCode.ROADMAP_ENTRY_LEFT,
                f'#{number} left the roadmap of pursuit #{locked.number} and stays in the pursuit, outside the roadmap.',
                number,
            )
    for number, position in sorted(placed.items()):
        if (row := memberships.get(number)) is None:
            session.add(models.RecordPursuit(record_number=number, pursuit_id=locked.id, roadmap_phase=position))
            effects.did(
                WriteEffectCode.PURSUIT_JOINED,
                f'#{number} joined pursuit #{locked.number} {locked.name}, in phase {position} of its roadmap.',
                number,
            )
        elif row.roadmap_phase != position:
            row.roadmap_phase = position
    session.flush()
    session.execute(
        delete(models.PursuitPhase).where(models.PursuitPhase.pursuit_id == locked.id, models.PursuitPhase.position > len(request.phases))
    )
    # The trigger on record_pursuits moved the version once for each row changed above, so the set writes the one it means.
    locked.roadmap_version = request.version + 1

    for number in joining:
        record = records[number]
        if record.kind not in CHECKED_KINDS:
            continue
        reason = f'Joined phase {placed[number]} of the roadmap of pursuit #{locked.number}, so a check rewrites it to today.'
        if record.check_requested_ts is None:
            effects.did(WriteEffectCode.CHECK_REQUESTED, f'#{number} is marked to be checked next, because it joined the roadmap.', number)
        request_check(record, schemas.CheckRequestCreate(reason=reason), actor, effects)


def furthest_steps(session: Session, numbers: Collection[int]) -> dict[int, StepName]:
    """Each record's furthest checked step, by number. A record with none checked is left out."""
    checked = checked_steps(session, numbers)
    return {number: cast(StepName, max(steps, key=WORKLOG_STEPS.index)) for number, steps in checked.items() if steps}


def current_phase(phases: Sequence[schemas.RoadmapPhase]) -> int | None:
    """The position of the lowest phase holding an open record, or None where every phase is closed or none exists."""
    return next((phase.position for phase in phases if not phase.is_closed), None)


def measure_holds(pursuit: models.Pursuit) -> bool | None:
    """Whether the pursuit's measure holds, read from its status, because a pursuit completes once its measure holds."""
    if pursuit.status == COMPLETED:
        return True
    return None if pursuit.measure is None else False


def roadmaps_of(session: Session, pursuits: Sequence[models.Pursuit], now: dt.datetime) -> dict[UUID, schemas.PursuitRoadmap]:
    """Each pursuit's roadmap by its id, every record in it read with its status, its furthest step and its holder."""
    ids = [pursuit.id for pursuit in pursuits]
    phases: dict[UUID, list[models.PursuitPhase]] = defaultdict(list)
    entries: dict[tuple[UUID, int], list[int]] = defaultdict(list)
    if ids:
        for phase in session.scalars(
            select(models.PursuitPhase).where(models.PursuitPhase.pursuit_id.in_(ids)).order_by(models.PursuitPhase.position)
        ):
            phases[phase.pursuit_id].append(phase)
        query = (
            select(models.RecordPursuit.pursuit_id, models.RecordPursuit.roadmap_phase, models.RecordPursuit.record_number)
            .where(models.RecordPursuit.pursuit_id.in_(ids), models.RecordPursuit.roadmap_phase.is_not(None))
            .order_by(models.RecordPursuit.record_number)
        )
        for pursuit_id, position, number in session.execute(query).all():
            if position is not None:
                entries[pursuit_id, position].append(number)
    numbers = [number for held in entries.values() for number in held]
    summaries = record_summaries(session, numbers)
    stages = furthest_steps(session, numbers)
    holders = {number: claim.holder for number, claim in live_claims(session, numbers, now).items()}
    roadmaps = {}
    for pursuit in pursuits:
        read = []
        for phase in phases.get(pursuit.id, []):
            records = [
                schemas.RoadmapRecord(
                    **summaries[number].model_dump(),
                    is_open=status_is_open(Kind(summaries[number].kind), summaries[number].status),
                    stage=stages.get(number),
                    held_by=holders.get(number),
                )
                for number in entries.get((pursuit.id, phase.position), [])
            ]
            read.append(
                schemas.RoadmapPhase(
                    position=phase.position,
                    ends_when=phase.ends_when,
                    is_closed=not any(record.is_open for record in records),
                    records=records,
                )
            )
        roadmaps[pursuit.id] = schemas.PursuitRoadmap(
            pursuit=pursuit.number,
            version=pursuit.roadmap_version,
            current_phase=current_phase(read),
            measure_holds=measure_holds(pursuit),
            phases=read,
        )
    return roadmaps


def roadmap_of(session: Session, pursuit: models.Pursuit) -> schemas.PursuitRoadmap:
    return roadmaps_of(session, [pursuit], dt.datetime.now(dt.UTC))[pursuit.id]
