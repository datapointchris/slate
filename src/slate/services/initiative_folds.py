"""Fold one initiative into another: its issues, documents and artifacts move, and its number leads to the other.

This is the merge `slate initiatives fold` writes, as an idea's fold does in `idea_folds.py`. Its
issues move first, then what its initiative rows wait on, then every row on its number through
`fold_rows_into`, which retires the number. What waited on it waits on the target.

A service client, or any caller under an upkeep pass, may fold only an unshaped initiative, one
holding no pitch and no design document. Shaped and designed initiatives merge rarely, so a person
decides those. Keying the rule on the caller as well as the pass means the upkeep client cannot
skip it by leaving its pass header off. A person may fold any initiative outside a pass. Each fold
keeps an `initiative_folds` row holding the initiative's rows and what moved, so `slate upkeep
undo` puts back the issues and each table that `CARRIED_BY_FOLD` marks returned.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import and_
from sqlalchemy import delete
from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from slate import models
from slate.models.record_redirect import FOLDED
from slate.services.idea_folds import CARRIED_BY_FOLD
from slate.services.idea_folds import AfterUndo
from slate.services.idea_folds import FoldedRows
from slate.services.idea_folds import fold_rows_into
from slate.services.idea_folds import returned
from slate.services.idea_folds import settle_claims
from slate.services.record_lookup import resolve_initiative
from slate.services.stored_rows import insert_stored_row
from slate.services.stored_rows import row_as_json
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

# The document kinds that make an initiative shaped, so no upkeep pass folds it.
SHAPING_KINDS = ('pitch', 'design')


@dataclass(frozen=True)
class NamedPart:
    """A table of parts named on their record as `<number>/<name>`, whose fold keeps each old address as a redirect row.

    `fold_ids` is the `initiative_folds` column that holds the ids the fold moved, and `redirect_to`
    the redirect's column naming the part.
    """

    part: type[models.Document] | type[models.Artifact]
    redirect: type[models.DocumentRedirect] | type[models.ArtifactRedirect]
    redirect_to: InstrumentedAttribute[int]
    fold_ids: str


# How undoing a fold moves back each table that `CARRIED_BY_FOLD` marks returned.
RETURNED_BY_UNDO = {
    models.Document.__tablename__: NamedPart(
        models.Document, models.DocumentRedirect, models.DocumentRedirect.document_id, 'moved_document_ids'
    ),
    models.Artifact.__tablename__: NamedPart(
        models.Artifact, models.ArtifactRedirect, models.ArtifactRedirect.artifact_id, 'moved_artifact_ids'
    ),
}

if (marked := {table for table, carry in CARRIED_BY_FOLD.items() if carry.after_undo is AfterUndo.RETURNED}) != RETURNED_BY_UNDO.keys():
    raise RuntimeError(
        f'CARRIED_BY_FOLD marks {sorted(marked)} returned by an undo, and RETURNED_BY_UNDO moves back {sorted(RETURNED_BY_UNDO)}. '
        'Say how undo_fold moves back each one there.'
    )


def rows_after_undo(after: AfterUndo) -> str:
    """The rows of each table that an undo leaves `after`, as a sentence lists them."""
    names = [carry.rows for carry in CARRIED_BY_FOLD.values() if carry.after_undo is after]
    return names[0] if len(names) == 1 else f'{", ".join(names[:-1])} and {names[-1]}'


@dataclass(frozen=True)
class FoldedInitiative:
    folded: int
    into: int
    issues: list[int]
    rows: FoldedRows


def lock_initiatives(session: Session, ref: str, into_ref: Any) -> tuple[models.Initiative, models.Initiative]:
    """Both initiatives, each `records` row locked, the lower number first. The same one twice answers 409."""
    folded, target = resolve_initiative(session, ref), resolve_initiative(session, str(into_ref))
    if folded.number == target.number:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='an initiative cannot fold into itself')
    for number in sorted((folded.number, target.number)):
        session.execute(select(models.Record.number).where(models.Record.number == number).with_for_update())
    return folded, target


def refuse_shaped(session: Session, initiative: models.Initiative) -> None:
    shaping = session.scalars(
        select(models.Document.name).where(models.Document.record_number == initiative.number, models.Document.kind.in_(SHAPING_KINDS))
    ).all()
    if shaping:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                'message': f'#{initiative.number} holds {", ".join(sorted(shaping))}, so it is shaped, and only a person folds a shaped '
                'initiative; an upkeep pass leaves it',
                'code': 'upkeep_fold_of_a_shaped_initiative',
            },
        )


def fold_initiative(
    session: Session, ref: str, into_ref: Any, actor: str, holder: str, only_unshaped: bool, now: dt.datetime, effects: WriteEffects
) -> FoldedInitiative:
    folded, target = lock_initiatives(session, ref, into_ref)
    if only_unshaped:
        refuse_shaped(session, folded)
    number, into, folded_id, target_id = folded.number, target.number, folded.id, target.id
    settle_claims(session, number, into, holder, now, effects)
    record_row = row_as_json(session, 'records', 'number', number)
    initiative_row = row_as_json(session, 'initiatives', 'id', folded_id)
    moved = returned(
        session,
        update(models.Issue).where(models.Issue.initiative_id == folded_id).values(initiative_id=target_id).returning(models.Issue.id),
    )
    issue_numbers = sorted(session.scalars(select(models.Issue.number).where(models.Issue.id.in_(moved))).all()) if moved else []
    parts_moved = {
        named.fold_ids: list(session.scalars(select(named.part.id).where(named.part.record_number == number)))
        for named in RETURNED_BY_UNDO.values()
    }

    edge = models.InitiativeDependency
    held = aliased(edge)
    session.execute(
        update(edge)
        .where(
            edge.initiative_id == folded_id,
            edge.depends_on_number != into,
            ~exists().where(and_(held.initiative_id == target_id, held.depends_on_number == edge.depends_on_number)),
        )
        .values(initiative_id=target_id)
        .execution_options(synchronize_session=False)
    )
    session.execute(
        update(edge)
        .where(
            edge.depends_on_number == number,
            edge.initiative_id != target_id,
            ~exists().where(and_(held.initiative_id == edge.initiative_id, held.depends_on_number == into)),
        )
        .values(depends_on_number=into)
        .execution_options(synchronize_session=False)
    )
    session.execute(delete(edge).where(edge.depends_on_number == number).execution_options(synchronize_session=False))

    rows = fold_rows_into(session, number, into, reason=FOLDED, redirected_ts=now, redirected_by=actor, kind=models.Initiative.RECORD_KIND)
    session.add(
        models.InitiativeFold(
            number=number,
            into_number=into,
            folded_ts=now,
            folded_by=actor,
            record_row=record_row,
            initiative_row=initiative_row,
            moved_issue_ids=moved,
            **parts_moved,
        )
    )
    for issue in issue_numbers:
        effects.did(WriteEffectCode.ISSUE_MOVED, f'Moved #{issue} from initiative #{number} into #{into}.', issue)
    return FoldedInitiative(folded=number, into=into, issues=issue_numbers, rows=rows)


def return_named_parts(session: Session, fold: models.InitiativeFold, named: NamedPart) -> list[str]:
    """Move back each part of one table that the fold moved and the target still holds, under the name its redirect row keeps.

    A fold that renamed a part on a clash so leaves it at its old address again. Drops every redirect
    from the folded number, and answers a line for each part that moved again since the fold.
    """
    moved: list[int] = getattr(fold, named.fold_ids)
    if not moved:
        return []
    part, redirect = named.part, named.redirect
    back = returned(
        session,
        update(part)
        .where(
            part.id.in_(moved), part.record_number == fold.into_number, named.redirect_to == part.id, redirect.record_number == fold.number
        )
        .values(record_number=fold.number, name=redirect.name)
        .returning(part.id),
    )
    session.execute(delete(redirect).where(redirect.record_number == fold.number).execution_options(synchronize_session=False))
    moved_on = session.execute(
        select(part.record_number, part.name).where(part.id.in_(set(moved) - set(back))).order_by(part.record_number, part.name)
    )
    return [f'{number}/{name} left #{fold.into_number} since the fold, so it stays where it is' for number, name in moved_on]


def undo_fold(session: Session, fold: models.InitiativeFold, actor: str, now: dt.datetime) -> list[str]:
    """Recreate the folded initiative, move back each issue and each `RETURNED_BY_UNDO` part still in the target, and drop the redirect.

    Answers what it did and left, in words: each issue or part that moved again since, the tables
    that returned, those whose rows stay with the target and those that went with the fold, each as
    `CARRIED_BY_FOLD` marks it.
    """
    left: list[str] = []
    if session.scalar(select(models.Record.number).where(models.Record.number == fold.number)) is not None:
        return [f'#{fold.number} exists again, so its fold was undone already']
    session.execute(delete(models.RecordRedirect).where(models.RecordRedirect.number == fold.number))
    insert_stored_row(session, models.Record.__tablename__, fold.record_row)
    insert_stored_row(session, models.Initiative.__tablename__, fold.initiative_row)
    folded_id = fold.initiative_row['id']
    target_id = session.scalar(select(models.Initiative.id).where(models.Initiative.number == fold.into_number))
    if fold.moved_issue_ids:
        back = returned(
            session,
            update(models.Issue)
            .where(models.Issue.id.in_(fold.moved_issue_ids), models.Issue.initiative_id == target_id)
            .values(initiative_id=folded_id)
            .returning(models.Issue.id),
        )
        if moved_on := set(fold.moved_issue_ids) - set(back):
            numbers = session.scalars(select(models.Issue.number).where(models.Issue.id.in_(moved_on))).all()
            left.extend(f'#{number} left #{fold.into_number} since the fold, so it stays where it is' for number in sorted(numbers))
    for named in RETURNED_BY_UNDO.values():
        left.extend(return_named_parts(session, fold, named))
    left.append(f'{rows_after_undo(AfterUndo.RETURNED)} return to #{fold.number} under the names they held')
    left.append(f"{rows_after_undo(AfterUndo.STAYS)} stay on #{fold.into_number}, since #{fold.number}'s fold")
    left.append(f"{rows_after_undo(AfterUndo.DROPPED)} went with #{fold.number}'s row at its fold")
    fold.undone_ts, fold.undone_by = now, actor
    session.expire_all()
    return left
