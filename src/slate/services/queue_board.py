"""Every open row of the queue, slim, for a board that polls it.

`services/work_queue.py` chooses each row, says where it sits and places it, so the board lists
`GET /queue`'s rows in `GET /queue`'s order. It reads only what each row draws, and builds no
`issue_views`, `initiative_views` or `idea_views` row, which join each record's refs, claim,
checks and steps. Its queries stay the same however many rows it answers. Each queued row says
where a move ahead or behind takes it, by the rules `services/queue_moves.py` holds for the rank
write.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy.orm import Session
from sqlalchemy.orm import load_only
from sqlalchemy.orm import selectinload

from slate import models
from slate import schemas
from slate.services.claim_views import live_claims_on_every_record
from slate.services.held_plans import held_plans
from slate.services.initiative_waits import holding_waits
from slate.services.issue_readiness import measure_readiness
from slate.services.issue_views import calendar_now
from slate.services.plan_overlaps import held_work
from slate.services.plan_overlaps import initiative_titles
from slate.services.plan_overlaps import open_issues_naming_paths
from slate.services.plan_overlaps import overlaps_with_held
from slate.services.queue_moves import Standing
from slate.services.queue_moves import board_moves
from slate.services.queue_moves import issue_standing
from slate.services.queue_moves import slot_standing
from slate.services.record_pursuits import issue_pursuits
from slate.services.record_pursuits import pursuits_of
from slate.services.record_scores import score_all
from slate.services.record_steps import initiative_step_views
from slate.services.work_queue import QueuePlacement
from slate.services.work_queue import QueueSpot
from slate.services.work_queue import idea_spot
from slate.services.work_queue import initiative_row_step
from slate.services.work_queue import issue_spot
from slate.services.work_queue import open_ideas
from slate.services.work_queue import open_initiative_rows
from slate.services.work_queue import path_overlaps
from slate.services.work_queue import queued_issues
from slate.services.work_queue import record_spot

ISSUE_COLUMNS = (
    load_only(
        models.Issue.number,
        models.Issue.title,
        models.Issue.type,
        models.Issue.rank,
        models.Issue.placed_score,
        models.Issue.initiative_id,
    ),
    selectinload(models.Issue.footprint).load_only(models.FootprintMember.repo, models.FootprintMember.joined_ts),
    selectinload(models.Issue.initiative).load_only(
        models.Initiative.number,
        models.Initiative.name,
        models.Initiative.status,
        models.Initiative.autofix,
    ),
)
INITIATIVE_COLUMNS = load_only(models.Initiative.number, models.Initiative.name, models.Initiative.rank, models.Initiative.placed_score)
IDEA_COLUMNS = load_only(models.Idea.number, models.Idea.title, models.Idea.rank, models.Idea.placed_score)


def queue_board(session: Session, zone: str) -> schemas.QueueBoard:
    """The queue as of now, every row slim, its deferral days read in `zone`."""
    today, now = calendar_now(zone)
    readiness = measure_readiness(session, today, now)
    scores = score_all(session, now, zone)
    held = live_claims_on_every_record(session, now)
    placement: QueuePlacement[schemas.QueueBoardRow] = QueuePlacement(held, held_plans(session, held))
    standings: dict[int, Standing] = {}

    def place(spot: QueueSpot, row: schemas.QueueBoardRow, standing: Standing) -> None:
        standings[row.number] = standing
        claim = placement.place(spot, row)
        if claim is not None:
            wait = claim.open_wait
            row.expires_ts = claim.expires_ts
            row.waiting = None if wait is None else schemas.ClaimWait.model_validate(wait)

    every_row = schemas.QueueFilter.model_validate({})
    issues = queued_issues(session, readiness, every_row, None, held, options=ISSUE_COLUMNS)
    path_issues = open_issues_naming_paths(session)
    asking = {issue.number: issue for issue in path_issues}
    work = held_work(session, held, path_issues)
    titles = initiative_titles(session, work.plans)

    def overlaps_of(number: int) -> list[schemas.PathOverlap]:
        if (issue := asking.get(number)) is None:
            return []
        own_plan = set() if issue.initiative is None else {issue.initiative}
        return path_overlaps(overlaps_with_held([issue], own_plan, work, titles))

    pursuits_of_issue = issue_pursuits(session, issues)
    for issue in issues:
        spot = issue_spot(readiness, issue, scores)
        place(
            spot,
            schemas.QueueBoardRow(
                **spot.row_fields(),
                slot=spot.key.slot_number,
                kind='issue',
                number=issue.number,
                title=issue.title,
                initiative=None if issue.initiative is None else schemas.InitiativeSummary.model_validate(issue.initiative),
                repos=[member.repo for member in issue.footprint],
                pursuits=pursuits_of_issue[issue.number],
                overlaps=overlaps_of(issue.number),
            ),
            # An issue filed since readiness was measured stands alone, as its spot places it.
            issue_standing(readiness, issue.id, issue.number, None if issue.initiative is None else issue.initiative.name)
            or slot_standing(issue.number, spot.key),
        )

    initiatives = open_initiative_rows(session, None, every_row, INITIATIVE_COLUMNS)
    ideas = open_ideas(session, every_row, None, IDEA_COLUMNS)
    steps = initiative_step_views(session, [initiative for initiative, _ in initiatives])
    pursuits = pursuits_of(session, [*(initiative.number for initiative, _ in initiatives), *(idea.number for idea in ideas)])
    waits_on: dict[int, list[int]] = defaultdict(list)
    for wait in holding_waits(session):
        waits_on[wait.initiative_number].append(wait.depends_on_number)

    for initiative, counts in initiatives:
        step = initiative_row_step(initiative.number, steps[initiative.number], counts.open_count, readiness, held)
        if step is None:
            continue
        spot = record_spot(readiness, initiative.number, initiative.placed_score, step, scores)
        place(
            spot,
            schemas.QueueBoardRow(
                **spot.row_fields(),
                slot=spot.key.slot_number,
                kind='initiative',
                number=initiative.number,
                title=initiative.name,
                repos=sorted(counts.repos or []),
                pursuits=pursuits.get(initiative.number, []),
                open_count=counts.open_count,
                waits_on=sorted(waits_on.get(initiative.number, [])),
            ),
            slot_standing(initiative.number, spot.key),
        )

    for idea in ideas:
        spot = idea_spot(readiness, idea, scores)
        place(
            spot,
            schemas.QueueBoardRow(
                **spot.row_fields(),
                slot=spot.key.slot_number,
                kind='idea',
                number=idea.number,
                title=idea.title,
                pursuits=pursuits.get(idea.number, []),
            ),
            slot_standing(idea.number, spot.key),
        )

    names = {initiative.number: initiative.name for initiative, _ in initiatives}

    def waiter(number: int) -> Standing:
        issue_id = readiness.unclosed_issue_by_number[number]
        found = issue_standing(readiness, issue_id, number, names.get(readiness.slot_of[issue_id]))
        assert found is not None, 'readiness places every unclosed issue it measured, and only those raise a row'
        return found

    queue = placement.queue_rows()
    for row, moves in zip(queue, board_moves([standings[row.number] for row in queue], waiter), strict=True):
        row.moves = moves
    return schemas.QueueBoard(read_ts=now, queue=queue, claimed=placement.claimed_rows())
