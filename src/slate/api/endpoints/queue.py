"""The queue: every kind of open work in the order to take it, read whole by `slate next` and slim by a board polling it."""

from typing import Annotated

from fastapi import APIRouter
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status

from slate import schemas
from slate.api.callers import DbSession
from slate.api.field_selection import IDEA
from slate.api.field_selection import INITIATIVE
from slate.api.field_selection import ISSUE
from slate.api.field_selection import Fields
from slate.api.field_selection import answer_space
from slate.api.field_selection import selects_answer_fields
from slate.api.field_selection import selects_resource_fields
from slate.api.read_declarations import SELDOM_UNCHANGED
from slate.api.read_declarations import Clock
from slate.api.read_declarations import answers_untagged
from slate.api.read_declarations import versioned
from slate.api.request_zone import RequestZone
from slate.api.resource_answers import Shape
from slate.api.resource_answers import serves_resource
from slate.schemas.resource import QueueOfResources
from slate.services.queue_board import queue_board
from slate.services.read_derivations import EVERY_DERIVATION
from slate.services.row_limit import PAGE_ROWS_MAX
from slate.services.row_limit import PageLimit
from slate.services.row_pages import PAGE_ANSWERED
from slate.services.row_pages import PageToken
from slate.services.row_pages import with_page
from slate.services.work_queue import read_queue
from slate.tracing.named_work import name_record

router = APIRouter()


@router.get('', response_model=schemas.Queue, status_code=status.HTTP_200_OK, responses=PAGE_ANSWERED)
@serves_resource(QueueOfResources)
@selects_resource_fields(ISSUE, INITIATIVE, IDEA, always=EVERY_DERIVATION)
@answers_untagged(because=SELDOM_UNCHANGED)
def read(
    session: DbSession,
    request: Request,
    response: Response,
    zone: RequestZone,
    filters: Annotated[schemas.QueueFilter, Query()],
    shape: Shape,
    selection: Fields,
    limit: PageLimit = PAGE_ROWS_MAX,
    page_token: PageToken = None,
):
    """Ideas, initiatives and issues in queue order, each with its step; the first row of `queue` is next.

    A pin sorts first, then the current phase of each active pursuit's roadmap, by the pursuit's
    focus factor and then by the roadmap's records waiting on each, then the placed score. A record
    standing as its own slot in a current phase reads `placed_by` `roadmap`. Each initiative's
    issues run together in its slot, in the order their ranks set. Held work
    is listed apart in `claimed`, by holder. `limit` and `page_token` page `queue`, and `claimed`
    comes whole on every page. `for_record` reads one record's work and everything it
    transitively waits on, ready or not. `X-Total-Count` counts every row of `queue`, and `Link`
    rel="next" reads its next page.
    """
    if filters.for_record is not None:
        name_record(filters.for_record)
    queue, page = read_queue(session, zone, filters, limit, page_token)
    return with_page(shape.answer(queue), request, response, page)


@router.get('/board', response_model=schemas.QueueBoard, status_code=status.HTTP_200_OK)
@selects_answer_fields(answer_space(schemas.QueueBoard))
@versioned(clocks={Clock.DAY, Clock.HELD_FOR, Clock.ENDS})
def board(session: DbSession, zone: RequestZone, selection: Fields):
    """Every open row of the queue in `GET /queue`'s order, each with only what a board draws, for a view polling it.

    It takes no filter and no `limit`, so a board counts, searches and cuts the rows itself.
    """
    return selection.answer(queue_board(session, zone))
