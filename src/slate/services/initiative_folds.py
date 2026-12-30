"""Fold one initiative into another: its issues, documents and artifacts move, and its number leads to the other.

This is the merge `slate initiatives fold` writes, as an idea's fold does in `idea_folds.py`. Its
issues move first, then what its initiative rows wait on, then every row on its number through
`fold_rows_into`, which retires the number. What waited on it waits on the target.

A service client, or any caller under an upkeep pass, may fold only an unshaped initiative, one
holding no pitch and no design document. Shaped and designed initiatives merge rarely, so a person
decides those. Keying the rule on the caller as well as the pass means the upkeep client cannot
skip it by leaving its pass header off. A person may fold any initiative outside a pass. Each fold
keeps an `initiative_folds` row holding the initiative's rows and what moved, so `slate upkeep
undo` puts the issues, documents and artifacts back.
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
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from slate import models
from slate.models.record_redirect import FOLDED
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
    documents = list(session.scalars(select(models.Document.id).where(models.Document.record_number == number)))
    artifacts = list(session.scalars(select(models.Artifact.id).where(models.Artifact.record_number == number)))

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
            moved_artifact_ids=artifacts,
        )
    )
    for issue in issue_numbers:
        effects.did(WriteEffectCode.ISSUE_MOVED, f'Moved #{issue} from initiative #{number} into #{into}.', issue)
    return FoldedInitiative(folded=number, into=into, issues=issue_numbers, rows=rows)


def undo_fold(session: Session, fold: models.InitiativeFold, actor: str, now: dt.datetime) -> list[str]:
    """Recreate the folded initiative, move back each issue, document and artifact still in the target, and drop the redirect.

    Each document and artifact takes back the name it held, which its redirect row keeps, so a fold
    that renamed one on a clash leaves it at its old address again.

    Answers what it left, in words: each issue or document that moved again since, and the rows that
    stay with the target, which are worklogs, claims, comments, checks, refs, tags, pursuits and step outcomes.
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
    if fold.moved_document_ids:
        document, redirect = models.Document, models.DocumentRedirect
        session.execute(
            update(document)
            .where(
                document.id.in_(fold.moved_document_ids),
                document.record_number == fold.into_number,
                redirect.document_id == document.id,
                redirect.record_number == fold.number,
            )
            .values(record_number=fold.number, name=redirect.name)
            .execution_options(synchronize_session=False)
        )
        session.execute(delete(redirect).where(redirect.record_number == fold.number).execution_options(synchronize_session=False))
    if fold.moved_artifact_ids:
        artifact, moved_from = models.Artifact, models.ArtifactRedirect
        session.execute(
            update(artifact)
            .where(
                artifact.id.in_(fold.moved_artifact_ids),
                artifact.record_number == fold.into_number,
                moved_from.artifact_id == artifact.id,
                moved_from.record_number == fold.number,
            )
            .values(record_number=fold.number, name=moved_from.name)
            .execution_options(synchronize_session=False)
        )
        session.execute(delete(moved_from).where(moved_from.record_number == fold.number).execution_options(synchronize_session=False))
    kept = 'worklogs, claims, comments, checks, refs, tags, pursuits and step outcomes'
    left.append(f"{kept} stay on #{fold.into_number}, since #{fold.number}'s fold")
    fold.undone_ts, fold.undone_by = now, actor
    session.expire_all()
    return left
