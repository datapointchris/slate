"""Fold one initiative into another: its issues and documents move, and its number leads to the other.

This is the merge `slate initiatives fold` writes, as an idea's fold does in `idea_folds.py`. Its
issues move first, then what its initiative rows wait on, then every row on its number through
`fold_rows_into`, which retires the number. What waited on it waits on the target.

An upkeep pass may fold only an unshaped initiative, one holding no pitch and no design
document. Shaped and designed initiatives merge rarely, so a person decides those. A person may
fold any initiative. Each fold keeps an `initiative_folds` row holding the initiative's rows and
what moved, so `slate upkeep undo` puts the issues and documents back.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from fastapi import status
from sqlalchemy import and_
from sqlalchemy import delete
from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import update
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from slate import models
from slate.models.record_redirect import FOLDED
from slate.services.idea_folds import FoldedRows
from slate.services.idea_folds import fold_rows_into
from slate.services.idea_folds import returned
from slate.services.idea_folds import settle_claims
from slate.services.record_lookup import resolve_initiative
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

# The document kinds that make an initiative shaped, so no upkeep pass folds it.
SHAPING_KINDS = ('pitch', 'design')


@dataclass(frozen=True)
class FoldedInitiative:
    folded: int
    into: int
    issues: list[int]
    rows: FoldedRows


def row_as_json(session: Session, table: str, column: str, value: Any) -> dict[str, Any]:
    return session.execute(text(f'SELECT to_jsonb(t) FROM {table} AS t WHERE t.{column} = :value'), {'value': value}).scalar_one()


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
    session: Session, ref: str, into_ref: Any, actor: str, holder: str, by_upkeep: bool, now: dt.datetime, effects: WriteEffects
) -> FoldedInitiative:
    folded, target = lock_initiatives(session, ref, into_ref)
    if by_upkeep:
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
    documents = list(session.scalars(select(models.Document.id).where(models.Document.record_number == number)))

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
            moved_document_ids=documents,
        )
    )
    for issue in issue_numbers:
        effects.did(WriteEffectCode.ISSUE_MOVED, f'Moved #{issue} from initiative #{number} into #{into}.', issue)
    return FoldedInitiative(folded=number, into=into, issues=issue_numbers, rows=rows)


def undo_fold(session: Session, fold: models.InitiativeFold, actor: str, now: dt.datetime) -> list[str]:
    """Recreate the folded initiative, move back each issue and document still in the target, and drop the redirect.

    Answers what it left, in words: each issue or document that moved again since, and the rows that
    stay with the target, which are worklogs, claims, comments, checks, refs, tags and pursuits.
    """
    left: list[str] = []
    if session.scalar(select(models.Record.number).where(models.Record.number == fold.number)) is not None:
        return [f'#{fold.number} exists again, so its fold was undone already']
    session.execute(delete(models.RecordRedirect).where(models.RecordRedirect.number == fold.number))
    session.execute(
        text('INSERT INTO records SELECT * FROM jsonb_populate_record(NULL::records, CAST(:row AS jsonb))'),
        {'row': json.dumps(fold.record_row)},
    )
    session.execute(
        text('INSERT INTO initiatives SELECT * FROM jsonb_populate_record(NULL::initiatives, CAST(:row AS jsonb))'),
        {'row': json.dumps(fold.initiative_row)},
    )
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
    if fold.moved_document_ids:
        session.execute(
            update(models.Document)
            .where(models.Document.id.in_(fold.moved_document_ids), models.Document.record_number == fold.into_number)
            .values(record_number=fold.number)
            .execution_options(synchronize_session=False)
        )
        session.execute(
            delete(models.DocumentRedirect)
            .where(models.DocumentRedirect.record_number == fold.number)
            .execution_options(synchronize_session=False)
        )
    left.append(f"worklogs, claims, comments, checks, refs, tags and pursuits stay on #{fold.into_number}, since #{fold.number}'s fold")
    fold.undone_ts, fold.undone_by = now, actor
    session.expire_all()
    return left
