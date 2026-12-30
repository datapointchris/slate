"""Upkeep passes: what waits, opening the one pass, its brief, leaving findings, finishing it, and undoing it.

A runner reads `pending`, opens a pass when something waits, and finishes it once its agent exits.
The agent reads the brief, writes with slate's ordinary routes under `Slate-Upkeep-Pass`, and
leaves each finding it judged needs nothing. `docs/upkeep.md` says why each part is there.
"""

import datetime as dt
import time
from typing import Annotated

from fastapi import APIRouter
from fastapi import Depends
from fastapi import status

from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.read_declarations import answers_untagged
from slate.api.request_zone import RequestZone
from slate.config import Settings
from slate.config import get_settings
from slate.database.writer_settings import writing_session
from slate.services import upkeep_passes
from slate.services import upkeep_undo
from slate.services.estimate_fit import fit_when_due
from slate.services.row_limit import CappedRowLimit
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffectCode

router = APIRouter()

PASS_LIST = 20
SlateSettings = Annotated[Settings, Depends(get_settings)]


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@router.get('/pending', response_model=schemas.UpkeepPending, status_code=status.HTTP_200_OK)
@answers_untagged(because="it reads upkeep_findings and each pass's lease, which leave no trail row")
def read_pending(session: DbSession, zone: RequestZone, settings: SlateSettings) -> schemas.UpkeepPending:
    """What a pass would act on now: changes and filings since the last finished pass, unscored slots a claim let go, and records due.

    `waiting` is true when a pass has something to do and no pass is open under a live lease. A
    runner starts its agent only then, so a second runner, or a runner during a pass, starts none.
    """
    return upkeep_passes.pending(session, now(), zone, settings)


@router.post('/passes', response_model=schemas.UpkeepPassOpened, status_code=status.HTTP_201_CREATED)
def open_(
    session: DbSession,
    zone: RequestZone,
    settings: SlateSettings,
    caller: CurrentCaller,
    effects: Effects,
    body: schemas.UpkeepRun | None = None,
) -> schemas.UpkeepPassOpened:
    """Open the one pass and answer its brief. Its range runs from the last finished pass's end.

    The brief lists every unscored slot a change touched. A body's `unscored` adds up to that many
    more, head of today's order first, for a backfill, and its `pathless` and `pursuitless` do the
    same for issues naming no paths and free issues reaching no pursuit. A pass opens whether or not
    anything waits. A pass open under a live lease answers 409 with `code: upkeep_pass_open` and
    its `upkeep_pass`. One whose lease lapsed is abandoned first, with a warning, and this pass
    counts its writes.
    """
    asked = body if body is not None else schemas.UpkeepRun()
    brief = upkeep_passes.open_pass(session, caller_actor(caller), writing_session(), now(), zone, settings, effects, asked)
    session.commit()
    return effects.answer(schemas.UpkeepPassOpened, brief=brief)


@router.get('/passes', response_model=list[schemas.UpkeepPassRead], status_code=status.HTTP_200_OK)
@answers_untagged(because='each pass answers its lease, which a renewal moves with no trail row')
def read_many(session: DbSession, limit: CappedRowLimit = PASS_LIST) -> list[schemas.UpkeepPassRead]:
    """The newest passes first, each with its range, its state and how it ended."""
    return upkeep_passes.list_passes(session, limit)


@router.get('/passes/{pass_id}', response_model=schemas.UpkeepPassShown, status_code=status.HTTP_200_OK)
@answers_untagged(because="it answers the pass's findings, written with no trail row")
def read_one(pass_id: int, session: DbSession) -> schemas.UpkeepPassShown:
    """One pass: what it wrote, its notification lines, and every finding it found, carried or settled."""
    return upkeep_passes.show(session, pass_id)


@router.get('/passes/{pass_id}/brief', response_model=schemas.UpkeepBrief, status_code=status.HTTP_200_OK)
@answers_untagged(because="it answers the pass's lease and findings, which leave no trail row")
def read_brief(pass_id: int, session: DbSession, zone: RequestZone, settings: SlateSettings) -> schemas.UpkeepBrief:
    """An open pass's brief, read again. An ended or lapsed pass answers 409."""
    return upkeep_passes.brief(session, pass_id, now(), zone, settings)


@router.post('/passes/{pass_id}/renew', response_model=schemas.UpkeepPassRenewed, status_code=status.HTTP_200_OK)
def renew(pass_id: int, session: DbSession, caller: CurrentCaller, effects: Effects) -> schemas.UpkeepPassRenewed:
    """Move the pass's lease on, as every stamped write does. Only its opener renews it."""
    upkeep = upkeep_passes.renew(session, pass_id, caller_actor(caller), now())
    session.commit()
    return effects.answer(schemas.UpkeepPassRenewed, upkeep_pass=upkeep_passes.pass_read(session, upkeep))


@router.post('/passes/{pass_id}/leave', response_model=schemas.UpkeepFindingsLeft, status_code=status.HTTP_200_OK)
def leave(
    pass_id: int, body: schemas.UpkeepLeave, session: DbSession, caller: CurrentCaller, effects: Effects
) -> schemas.UpkeepFindingsLeft:
    """Settle each finding the agent judged and left as it is, with its note. It renews the lease."""
    left = upkeep_passes.leave(session, pass_id, caller_actor(caller), body.findings, body.note, now())
    session.commit()
    for finding in left:
        effects.did(
            WriteEffectCode.FINDINGS_SETTLED,
            f'Left finding {finding.id}: {finding.summary}',
            finding.numbers[0] if finding.numbers else None,
        )
    return effects.answer(schemas.UpkeepFindingsLeft, left=[upkeep_passes.finding_read(finding) for finding in left])


@router.post('/passes/{pass_id}/finish', response_model=schemas.UpkeepPassFinished, status_code=status.HTTP_200_OK)
def finish(pass_id: int, session: DbSession, zone: RequestZone, caller: CurrentCaller, effects: Effects) -> schemas.UpkeepPassFinished:
    """End the pass `finished`, settle each owed finding a stamped write reached, move the cursor to its end, and place each slot.

    Each open record whose effective score moved past the replace threshold is placed at it,
    stamped with the pass. Only its opener finishes it. A pass no longer open answers 409 naming who ended it and how,
    and a lapsed one answers 409 `upkeep_pass_lapsed`.

    Once the finish commits, it fits the estimate's constants where none was fitted, where the newest
    set is a week old, or where the weights changed since it. The fit runs in a transaction of its own
    under the caller's `slate.upkeep.run`, and an `estimate fit` line in the summary says how it ended.
    A fit that raises warns `estimate_fit_failed`, and the finish still answers 200.
    """
    began = time.monotonic()
    actor = caller_actor(caller)
    summary = upkeep_passes.finish(session, pass_id, actor, now(), zone)
    session.commit()
    if summary.written:
        effects.did(WriteEffectCode.FINDINGS_SETTLED, f'Settled {len(summary.written)} findings its writes reached.')
    if summary.placed:
        effects.did(WriteEffectCode.SLOTS_PLACED, f'Placed {len(summary.placed)} slots whose scores moved past the replace threshold.')
    fitted = fit_when_due(session, actor, now(), began, effects)
    if fitted is not None:
        summary.lines.append(fitted)
    return effects.answer(schemas.UpkeepPassFinished, summary=summary)


@router.post('/passes/{pass_id}/undo', response_model=schemas.UpkeepPassUndone, status_code=status.HTTP_200_OK)
def undo(pass_id: int, session: DbSession, caller: CurrentCaller, effects: Effects) -> schemas.UpkeepPassUndone:
    """Write back each value that the pass wrote, where the field still holds it, and name the rest.

    A person's verb: no service scope reaches it. Each field it writes back is held against every
    later pass, as a person's own reversal is.
    """
    upkeep, fields = upkeep_undo.undo(session, pass_id, caller_actor(caller), now(), effects)
    session.commit()
    return effects.answer(schemas.UpkeepPassUndone, upkeep_pass=upkeep_passes.pass_read(session, upkeep), fields=fields)
