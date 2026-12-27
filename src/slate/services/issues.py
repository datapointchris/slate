"""Create issues, and the checks every create and edit of one makes."""

from fastapi import HTTPException
from fastapi import status
from sqlalchemy.orm import Session

from slate import models
from slate import schemas
from slate.models.initiative import TERMINAL_INITIATIVE_STATUSES
from slate.services.footprint import created_members
from slate.services.idea_promotion import PromotedIdea
from slate.services.idea_promotion import in_place_of
from slate.services.likely_duplicates import warn_likely_duplicates
from slate.services.plan_overlaps import warn_open_issues_sharing_paths
from slate.services.record_lookup import resolve_initiative
from slate.services.record_lookup import resolve_issue
from slate.services.record_lookup import resolve_labels
from slate.services.record_pins import carry_pin
from slate.services.record_pursuits import drop_issue_pursuits
from slate.services.record_pursuits import resolve_pursuits
from slate.services.record_pursuits import set_record_pursuits
from slate.services.record_refs import link_refs
from slate.services.record_tags import resolve_tags
from slate.services.record_tags import set_record_tags
from slate.services.vocabulary import validate_lookup
from slate.services.wait_cycles import read_wait_graph
from slate.services.wait_cycles import refuse_wait_loop
from slate.services.write_effects import WriteEffects

# A new issue starts in one of these. Working it reaches every later status.
CREATE_STATUSES = ('incoming', 'open')

# The filer holds the context, so an issue that no initiative or parent holds names its own choice.
AUTOFIX_CHOICE_MISSING = (
    'An issue in no initiative and under no parent needs an autofix choice: autofix true (--autofix) '
    'where one small commit per repo carries the whole issue, something written decides the change, '
    'a test or command shows it holds and nothing needs a person, else autofix false (--autofix=false)'
)


def unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def ensure_initiative_open(initiative: models.Initiative) -> None:
    if initiative.status in TERMINAL_INITIATIVE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Initiative {initiative.name!r} is {initiative.status}. Reopen it before filing work into it.',
        )


def ensure_parent_open(parent: models.Issue) -> None:
    """A closed issue takes no unclosed children: a completed one would be finished with work still open."""
    if parent.is_closed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'#{parent.number} is {parent.status}. Reopen it before filing work under it.',
        )


def set_labels(session: Session, issue: models.Issue, slugs: list[str]) -> None:
    """Make the issue's labels exactly `slugs`, keeping the assignment rows that stay."""
    wanted = {label.id for label in resolve_labels(session, slugs)}
    kept = [assignment for assignment in issue.label_assignments if assignment.label_id in wanted]
    held = {assignment.label_id for assignment in kept}
    issue.label_assignments = kept + [models.IssueLabelAssignment(label_id=label_id) for label_id in sorted(wanted - held)]


def new_issue(
    session: Session, issue: schemas.IssueCreate, linked_by: str, effects: WriteEffects, from_idea: PromotedIdea | None = None
) -> models.Issue:
    """Add an issue after every check a create makes, and link its refs as `linked_by`.

    It warns of each open record the issue reads like, and of each open issue sharing a path with it.

    Its record goes last and takes its writer's flow, as every new one does. In place of an idea, it
    keeps the idea's record, `id` and `created_ts`, with the place, pin and flow the record holds.
    A record keeps its tags where `issue` names none, and a new one holds none. Its pursuits go the
    same way in no initiative, and in one they drop, warning `pursuits_dropped` for each.
    """
    if issue.status not in CREATE_STATUSES:
        raise unprocessable(f'A new issue starts as {" or ".join(CREATE_STATUSES)}, not {issue.status!r}')
    if issue.autofix is None and issue.initiative is None and issue.parent is None:
        raise unprocessable(AUTOFIX_CHOICE_MISSING)
    validate_lookup(session, models.IssueType, issue.type, 'issue type')
    footprint = created_members(issue)
    tags = resolve_tags(session, issue.tags)

    db_issue = models.Issue(
        title=issue.title,
        description=issue.description,
        acceptance=issue.acceptance,
        footprint=footprint,
        type=issue.type,
        status=issue.status,
        deferred_until_date=issue.deferred_until_date,
        waits_on_event=issue.waits_on_event,
        autofix=bool(issue.autofix),
        **in_place_of(from_idea),
    )
    filed_under = None
    if issue.initiative is not None:
        initiative = resolve_initiative(session, issue.initiative)
        ensure_initiative_open(initiative)
        db_issue.initiative_id = initiative.id
        filed_under = initiative.number
    if issue.parent is not None:
        parent = resolve_issue(session, issue.parent)
        ensure_parent_open(parent)
        db_issue.parent_id = parent.id
    if issue.discovered_from is not None:
        db_issue.discovered_from_id = resolve_issue(session, issue.discovered_from).id
    depends_on = [resolve_issue(session, ref) for ref in dict.fromkeys(issue.depends_on)]
    session.add(db_issue)
    set_labels(session, db_issue, issue.labels)
    session.flush()
    if issue.pin_for is not None and issue.pin_via is not None:
        carry_pin(db_issue.record, issue.pin_for, issue.pin_via)
    if 'tags' in issue.model_fields_set:
        set_record_tags(session, db_issue.number, tags)
    if from_idea is not None and db_issue.initiative_id is not None:
        drop_issue_pursuits(session, db_issue.number, effects)
    elif 'pursuits' in issue.model_fields_set:
        set_record_pursuits(session, db_issue.number, resolve_pursuits(session, issue.pursuits), effects)
    link_refs(session, db_issue.number, issue.refs, None, linked_by, effects)
    # Each edge that the new issue adds touches it, so any loop closed by them runs through it.
    graph = read_wait_graph(session)
    for blocker in depends_on:
        graph.add_dependency(db_issue.number, blocker.number)
    refuse_wait_loop(graph, db_issue.number)
    for blocker in depends_on:
        session.add(models.IssueDependency(issue_id=db_issue.id, depends_on_id=blocker.id))
    session.flush()
    warn_likely_duplicates(session, db_issue.number, db_issue.title, {member.repo for member in footprint}, effects, filed_under)
    warn_open_issues_sharing_paths(session, db_issue, effects)
    return db_issue
