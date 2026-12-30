"""Every side effect and warning of a write, gathered while it runs and answered with it.

Nothing in slate happens implicitly. A write that changes anything its request did not name says
so in its answer, and so does a write that went through a conflict a caller should look at. A
handler takes `Effects`, passes it to whatever does the work, and answers `effects.answer(...)`.
"""

import datetime as dt
import enum
from typing import Annotated
from zoneinfo import ZoneInfo

import structlog
from fastapi import Depends
from opentelemetry import trace

from slate.api.request_zone import CALENDAR_FALLBACK_ZONE
from slate.api.request_zone import RequestZone
from slate.schemas.write_effects import WriteEffect
from slate.schemas.write_effects import Written
from slate.tracing.named_work import RECORD_NUMBER

logger = structlog.get_logger()

WRITE_EFFECT_CODE = 'slate.write_effect.code'


class WriteEffectCode(enum.StrEnum):
    """The key of each side effect and warning, so a client and a test branch on it rather than on its sentence."""

    # Side effects: a change the request did not name.
    ANCESTOR_REOPENED = 'ancestor_reopened'
    CLAIM_ENDED = 'claim_ended'
    EXPIRED_CLAIM_ENDED = 'expired_claim_ended'
    PIN_CLEARED = 'pin_cleared'

    # Warnings on a pin write that changed nothing.
    ALREADY_PINNED = 'already_pinned'
    NOT_PINNED = 'not_pinned'

    # A check clearing the request it answered, and warnings on a request or withdrawal that changed nothing.
    CHECK_REQUEST_CLEARED = 'check_request_cleared'
    ALREADY_CHECK_REQUESTED = 'already_check_requested'
    NOT_CHECK_REQUESTED = 'not_check_requested'

    # Side effects on worklogs and a claim's waits.
    WORKLOG_OPENED = 'worklog_opened'
    WORKLOG_ENDED = 'worklog_ended'
    SESSION_LEFT_WORKLOG = 'session_left_worklog'
    SESSION_REJOINED_WORKLOG = 'session_rejoined_worklog'
    CLAIM_MOVED_TO_WORKLOG = 'claim_moved_to_worklog'
    WAIT_ENDED = 'wait_ended'

    # Side effects of deleting a record: what went with it, and each other record it changed.
    CLAIMS_DELETED = 'claims_deleted'
    WORKLOGS_DELETED = 'worklogs_deleted'
    DOCUMENTS_DELETED = 'documents_deleted'
    ARTIFACTS_DELETED = 'artifacts_deleted'
    ARTIFACT_UNLINKED = 'artifact_unlinked'
    COMMENTS_DELETED = 'comments_deleted'
    CHECKS_DELETED = 'checks_deleted'
    CHILD_DETACHED = 'child_detached'
    DEPENDENCY_REMOVED = 'dependency_removed'
    ISSUE_DETACHED = 'issue_detached'

    # A side effect of deleting a label: each issue it is taken off.
    LABEL_REMOVED = 'label_removed'

    # A side effect of deleting a tag: each record it is taken off.
    TAG_REMOVED = 'tag_removed'

    # A warning on deleting a record another holder's live claim was on.
    DELETED_ANOTHERS_CLAIM = 'deleted_anothers_claim'

    # Side effects of setting a focus: it ended the focus in force, or one already past its
    # `until_date`. Warnings on a focus write: an end found the focus already past its
    # `until_date`, or none to end, a set named what the focus in force holds, and named shares
    # leave part of the work to no pursuit.
    FOCUS_REPLACED = 'focus_replaced'
    LAPSED_FOCUS_ENDED = 'lapsed_focus_ended'
    FOCUS_LAPSED = 'focus_lapsed'
    NO_FOCUS_TO_END = 'no_focus_to_end'
    FOCUS_UNCHANGED = 'focus_unchanged'
    SHARES_UNDER_ONE = 'shares_under_one'

    # A warning on linking a ref that a record already carries.
    REF_ALREADY_LINKED = 'ref_already_linked'

    # A warning on dropping an issue's own pursuits as it joins an initiative, or as an idea lands in an issue in one.
    PURSUITS_DROPPED = 'pursuits_dropped'

    # Side effects of a roadmap set: a record it placed in the pursuit, one it left out that stays in
    # the pursuit outside the roadmap, and one it marked to be checked next.
    PURSUIT_JOINED = 'pursuit_joined'
    ROADMAP_ENTRY_LEFT = 'roadmap_entry_left'
    CHECK_REQUESTED = 'check_requested'
    # A warning on a write that took a record's place in a roadmap, as leaving the pursuit or a fold
    # into a record already in a roadmap does, and a fold's target taking the folded record's place.
    ROADMAP_ENTRY_DROPPED = 'roadmap_entry_dropped'
    ROADMAP_ENTRY_MOVED = 'roadmap_entry_moved'

    # Side effects of folding an idea into the record that covers it: each row moved there, the
    # holder's claim moving with them, each redirect that led to the idea now leading there, and
    # the idea's number leading there. A warning that the idea's pin went with its record.
    WORKLOG_MOVED = 'worklog_moved'
    CLAIM_MOVED = 'claim_moved'
    CLAIMS_MOVED = 'claims_moved'
    COMMENTS_MOVED = 'comments_moved'
    CHECKS_MOVED = 'checks_moved'
    DOCUMENT_MOVED = 'document_moved'
    ARTIFACT_MOVED = 'artifact_moved'
    REFS_MOVED = 'refs_moved'
    TAGS_MOVED = 'tags_moved'
    PURSUITS_MOVED = 'pursuits_moved'
    STEP_OUTCOMES_MOVED = 'step_outcomes_moved'
    REDIRECT_RETARGETED = 'redirect_retargeted'
    RECORD_REDIRECTED = 'record_redirected'
    PIN_DROPPED = 'pin_dropped'
    # An initiative's fold moving each of its issues into the target.
    ISSUE_MOVED = 'issue_moved'

    # Side effects of an upkeep pass: one abandoned when the next opened, findings a finish settled,
    # and what an undo wrote back or left.
    UPKEEP_PASS_ABANDONED = 'upkeep_pass_abandoned'
    FINDINGS_SETTLED = 'findings_settled'
    FIELD_WRITTEN_BACK = 'field_written_back'
    FIELD_MOVED_SINCE = 'field_moved_since'
    NO_UNDO = 'no_undo'
    # Each slot an upkeep finish placed at a new score.
    SLOTS_PLACED = 'slots_placed'

    # A weights set keeping the row it replaced, or naming a file already in force, or moving the cost
    # unit that every judged benefit counts in.
    WEIGHTS_REPLACED = 'weights_replaced'
    WEIGHTS_UNCHANGED = 'weights_unchanged'
    COST_UNIT_CHANGED = 'cost_unit_changed'

    # A cost rates push keeping a held rate because its own counted under half the events a day, or was measured over an older
    # window. A replacing push removing a rate it leaves out. A push changing no rate.
    COST_RATE_KEPT = 'cost_rate_kept'
    COST_RATE_STALE = 'cost_rate_stale'
    COST_RATE_REMOVED = 'cost_rate_removed'
    COST_RATES_UNCHANGED = 'cost_rates_unchanged'

    # A fit writing a set of the estimate's constants into force. A fit scoring no issue, so it writes none. A search
    # stopped by its deadline or its last round before a round moved nothing. A weekly fit at an upkeep finish that raised.
    ESTIMATE_PARAMS_FITTED = 'estimate_params_fitted'
    ESTIMATE_PARAMS_UNSCORED = 'estimate_params_unscored'
    ESTIMATE_FIT_CUT_SHORT = 'estimate_fit_cut_short'
    ESTIMATE_FIT_FAILED = 'estimate_fit_failed'

    # A benefit judgment that replaced an earlier one, and a fold giving its target the folded record's.
    BENEFIT_REJUDGED = 'benefit_rejudged'
    BENEFIT_CARRIED = 'benefit_carried'

    # A side effect of deleting a record that numbers were folded into: each such number goes with it.
    REDIRECT_DELETED = 'redirect_deleted'

    # A warning on creating a record whose title reads like an open record's.
    POSSIBLE_DUPLICATE = 'possible_duplicate'

    # A commit link adding a repo or paths to its issue's footprint, and a path it left out.
    FOOTPRINT_GREW = 'footprint_grew'
    PATH_REFUSED = 'path_refused'
    # An edit removing a repo from an issue's footprint, a commit's member included.
    FOOTPRINT_MEMBER_LEFT = 'footprint_member_left'
    # A warning on a create or an edit naming a footprint, for each other open issue that shares a path with it.
    OPEN_ISSUES_SHARING_PATHS = 'open_issues_sharing_paths'

    # Warnings on a claim write that changed nothing, or went through without the lease asked for.
    ALREADY_HELD = 'already_held'
    CLAIM_HAD_EXPIRED = 'claim_had_expired'
    LEASE_ALREADY_LONGER = 'lease_already_longer'
    NOTHING_READY = 'nothing_ready'
    PASSED_OVER_PLAN = 'passed_over_plan'
    NOTHING_TO_RELEASE = 'nothing_to_release'
    RELEASED_ANOTHERS_CLAIM = 'released_anothers_claim'
    ALREADY_WAITING = 'already_waiting'
    NOT_WAITING = 'not_waiting'

    # Warnings on a worklog write that changed nothing, or went through beside something open.
    ALREADY_JOINED = 'already_joined'
    ALREADY_LINKED = 'already_linked'
    WORKLOG_ALREADY_ENDED = 'worklog_already_ended'
    CLAIM_STILL_HELD = 'claim_still_held'
    OPEN_WORKLOG = 'open_worklog'

    # Warnings on an amounts report: it matched what slate holds, it read less of the session than
    # slate holds, or another session reported some of its moments first.
    USAGE_UNCHANGED = 'usage_unchanged'
    USAGE_STALE = 'usage_stale'
    MOMENTS_HELD_BY_ANOTHER_SESSION = 'moments_held_by_another_session'
    # An amounts report named a kind that the weights in force leave out, so it counts at weight 0.
    KINDS_UNDECLARED = 'kinds_undeclared'

    # Warnings on writing a document or artifact version that wrote nothing, or names no worklog.
    DOCUMENT_UNCHANGED = 'document_unchanged'
    ARTIFACT_UNCHANGED = 'artifact_unchanged'
    NO_WORKLOG = 'no_worklog'

    # Warnings on a hold, about the record held and its neighbors.
    RECORD_CLOSED = 'record_closed'
    INCOMING = 'incoming'
    DEFERRED = 'deferred'
    WAITS_ON_EVENT = 'waits_on_event'
    SHELVED = 'shelved'
    OPEN_DEPENDENCY = 'open_dependency'
    MERGE_HELD = 'merge_held'
    INITIATIVE_WAITS = 'initiative_waits'
    OPEN_CHILDREN = 'open_children'
    CLAIMED_INITIATIVE = 'claimed_initiative'
    CLAIMED_ISSUE_IN_INITIATIVE = 'claimed_issue_in_initiative'
    CLAIMED_PARENT = 'claimed_parent'
    CLAIMED_CHILD = 'claimed_child'
    CLAIMED_DEPENDENT = 'claimed_dependent'
    CLAIMED_OVERLAPPING_PATHS = 'claimed_overlapping_paths'


class WriteEffects:
    """The side effects and warnings of one request's write, written for a reader in `zone`. FastAPI builds one per request."""

    def __init__(self, zone: str = CALENDAR_FALLBACK_ZONE) -> None:
        self.zone = zone
        self.side_effects: list[WriteEffect] = []
        self.warnings: list[WriteEffect] = []

    def moment(self, ts: dt.datetime) -> str:
        """`ts` to the minute on the reader's clock, naming the zone, so a message agrees with the times the CLI prints."""
        return f'{ts.astimezone(ZoneInfo(self.zone)):%Y-%m-%d %H:%M %Z}'

    def attempt(self) -> WriteEffects:
        """A gathering for one attempt, on the same clock, that `merge` takes on once the attempt succeeds."""
        return WriteEffects(self.zone)

    def did(self, code: WriteEffectCode, message: str, record: int | None = None) -> None:
        self.side_effects.append(WriteEffect(code=code, message=message, record=record))
        logger.info('write_side_effect', code=code, record=record)

    def warn(self, code: WriteEffectCode, message: str, record: int | None = None) -> None:
        self.warnings.append(WriteEffect(code=code, message=message, record=record))
        logger.info('write_warning', code=code, record=record)

    def merge(self, other: WriteEffects) -> None:
        """Take on what an attempt gathered once it succeeds, so a rolled-back attempt reports nothing."""
        self.side_effects.extend(other.side_effects)
        self.warnings.extend(other.warnings)

    def answer[W: Written](self, schema: type[W], **written: object) -> W:
        """The write's answer. Each side effect and warning also becomes an event on the request's span.

        An event carries the effect's code and record, so a trace names every record a write changed
        beside the one it was asked about. Its message stays off the span, since it quotes titles.
        """
        span = trace.get_current_span()
        for event, effects in (('slate.write_side_effect', self.side_effects), ('slate.write_warning', self.warnings)):
            for effect in effects:
                attributes: dict[str, str | int] = {WRITE_EFFECT_CODE: effect.code}
                if effect.record is not None:
                    attributes[RECORD_NUMBER] = effect.record
                span.add_event(event, attributes)
        return schema(side_effects=self.side_effects, warnings=self.warnings, **written)


def request_effects(zone: RequestZone) -> WriteEffects:
    return WriteEffects(zone)


Effects = Annotated[WriteEffects, Depends(request_effects)]
