"""The closed vocabularies and limits the CLI keeps its own copy of, written where the CLI's suite reads them."""

import json
from pathlib import Path
from typing import get_args

import pytest

from slate.api.endpoints import issues
from slate.api.endpoints.claims import ClaimStateFilter
from slate.api.endpoints.initiatives import InitiativeSort
from slate.api.endpoints.worklogs import WorklogStateFilter
from slate.models.document import DOCUMENT_KINDS
from slate.models.initiative import ALWAYS_PLANNED_STEPS
from slate.models.initiative import INITIATIVE_STATUSES
from slate.models.initiative import TERMINAL_INITIATIVE_STATUSES
from slate.models.issue import CLOSED_ISSUE_STATUSES
from slate.models.issue import DEPENDENCY_HOLDS
from slate.models.issue import ISSUE_STATUSES
from slate.models.issue import ISSUE_TYPES
from slate.models.pursuit import PURSUIT_STATUSES
from slate.models.record import Kind
from slate.models.worklog import OPTIONAL_STEPS
from slate.models.worklog import REVIEWED_STEPS
from slate.models.worklog import WORKLOG_LINK_KINDS
from slate.models.worklog import WORKLOG_STEPS
from slate.schemas.forecasts import ForecastGrouping
from slate.schemas.forecasts import Lane
from slate.schemas.idea import FIELDS_OF_KIND
from slate.schemas.idea import IDEA_ENDINGS
from slate.schemas.idea import SHARED_FIELDS
from slate.schemas.idea import IdeaStateFilter
from slate.schemas.idea import PromotedKind
from slate.schemas.queue import PlacedBy
from slate.schemas.queue import Step
from slate.schemas.record_scores import BANDS
from slate.services import record_lifecycle
from slate.services.issues import CREATE_STATUSES
from slate.services.row_limit import PAGE_ROWS_MAX
from slate.services.row_limit import RECORD_LIMIT_MAX

VOCABULARIES_DOCUMENT = Path(__file__).parent / 'testdata' / 'cli-vocabularies.json'


def test_the_document_the_cli_reads_holds_the_vocabularies_it_copies():
    """The CLI refuses a value outside its copy before sending it, so a copy left behind refuses what the API takes.

    A stale file is rewritten here and the test fails, so the change is committed beside the vocabulary.
    """
    table = {
        'claim_states': list(get_args(ClaimStateFilter)),
        'worklog_states': list(get_args(WorklogStateFilter)),
        'idea_states': list(get_args(IdeaStateFilter)),
        'worklog_steps': WORKLOG_STEPS,
        'worklog_link_kinds': WORKLOG_LINK_KINDS,
        'issue_statuses': [*ISSUE_STATUSES, issues.ALL_STATUSES],
        'issue_create_statuses': list(CREATE_STATUSES),
        'issue_statuses_closed': CLOSED_ISSUE_STATUSES,
        'issue_types': ISSUE_TYPES,
        'dependency_holds': DEPENDENCY_HOLDS,
        'bands': list(BANDS),
        'initiative_statuses': [*INITIATIVE_STATUSES, record_lifecycle.ALL_STATUSES],
        'initiative_sorts': list(get_args(InitiativeSort)),
        'initiative_statuses_closed': TERMINAL_INITIATIVE_STATUSES,
        'initiative_optional_steps': OPTIONAL_STEPS,
        'initiative_always_planned_steps': ALWAYS_PLANNED_STEPS,
        'initiative_reviewed_steps': list(REVIEWED_STEPS),
        'forecast_lanes': list(get_args(Lane)),
        'forecast_groupings': list(get_args(ForecastGrouping)),
        'pursuit_statuses': [*PURSUIT_STATUSES, record_lifecycle.ALL_STATUSES],
        'record_kinds': [kind.value for kind in Kind],
        'document_kinds': DOCUMENT_KINDS,
        'queue_steps': list(get_args(Step)),
        'placed_by': list(get_args(PlacedBy)),
        'promote_kinds': list(get_args(PromotedKind)),
        'promote_initiative_fields': sorted(FIELDS_OF_KIND['initiative']),
        'promote_issue_fields': sorted(FIELDS_OF_KIND['issue']),
        'promote_shared_fields': sorted(SHARED_FIELDS),
        'idea_endings': IDEA_ENDINGS,
        'record_limit_max': RECORD_LIMIT_MAX,
        'page_rows_max': PAGE_ROWS_MAX,
    }
    document = json.dumps(table, indent=2) + '\n'
    if not VOCABULARIES_DOCUMENT.exists() or VOCABULARIES_DOCUMENT.read_text() != document:
        VOCABULARIES_DOCUMENT.write_text(document)
        pytest.fail(f'{VOCABULARIES_DOCUMENT} did not hold the vocabularies the CLI copies and has been rewritten; commit it')
