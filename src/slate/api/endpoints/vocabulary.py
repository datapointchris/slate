"""Every closed value a field accepts."""

from fastapi import APIRouter
from fastapi import Request
from fastapi import status
from sqlalchemy import select

from slate import models
from slate import schemas
from slate.api.callers import DbSession
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import field_vocabulary
from slate.api.field_selection import selects_answer_fields
from slate.api.read_declarations import versioned
from slate.models.claim import CLAIM_WAIT_KINDS
from slate.models.document import DOCUMENT_KINDS
from slate.models.initiative import INITIATIVE_STATUSES
from slate.models.issue import ISSUE_STATUSES
from slate.models.issue import ISSUE_TYPES
from slate.models.pursuit import PURSUIT_STATUSES
from slate.models.record_check import CHECK_VERDICTS
from slate.schemas.idea import IDEA_ENDINGS
from slate.schemas.queue import QUEUE_STEPS
from slate.schemas.record_scores import BANDS
from slate.services.issue_views import label_views
from slate.services.record_tags import tag_views

router = APIRouter()


@router.get('', response_model=schemas.Vocabulary, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.Vocabulary))
@versioned()
def read(session: DbSession, request: Request, selection: Fields):
    """Every value the closed fields accept, with the open issue count per label and the open record counts per tag.

    Statuses and types come back in their lifecycle order rather than the
    table's, so a client can render them as given.
    """
    issue_statuses = set(session.scalars(select(models.IssueStatus.name)).all())
    issue_types = set(session.scalars(select(models.IssueType.name)).all())
    initiative_statuses = set(session.scalars(select(models.InitiativeStatus.name)).all())
    pursuit_statuses = set(session.scalars(select(models.PursuitStatus.name)).all())
    document_kinds = set(session.scalars(select(models.DocumentKind.name)).all())
    check_verdicts = set(session.scalars(select(models.CheckVerdict.name)).all())
    worklog_steps = session.scalars(select(models.WorklogStep).order_by(models.WorklogStep.position)).all()
    wait_kinds = {kind.name: kind for kind in session.scalars(select(models.ClaimWaitKind)).all()}
    return selection.answer(
        schemas.Vocabulary(
            issue_statuses=in_declared_order(issue_statuses, ISSUE_STATUSES),
            issue_types=in_declared_order(issue_types, ISSUE_TYPES),
            initiative_statuses=in_declared_order(initiative_statuses, INITIATIVE_STATUSES),
            pursuit_statuses=in_declared_order(pursuit_statuses, PURSUIT_STATUSES),
            document_kinds=in_declared_order(document_kinds, DOCUMENT_KINDS),
            check_verdicts=in_declared_order(check_verdicts, CHECK_VERDICTS),
            claim_wait_kinds=[
                schemas.ClaimWaitKind.model_validate(wait_kinds[name]) for name in in_declared_order(set(wait_kinds), CLAIM_WAIT_KINDS)
            ],
            idea_endings=IDEA_ENDINGS,
            bands=list(BANDS),
            worklog_steps=[schemas.WorklogStep.model_validate(step) for step in worklog_steps],
            queue_steps=QUEUE_STEPS,
            labels=label_views(session),
            tags=tag_views(session),
            fields=field_vocabulary(request.app.state.route_templates),
        )
    )


def in_declared_order(values: set[str], declared: list[str]) -> list[str]:
    """The declared values first in their order, then any the table holds beyond them."""
    return [v for v in declared if v in values] + sorted(values - set(declared))
