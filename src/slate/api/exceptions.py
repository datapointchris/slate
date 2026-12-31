import enum
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastapi import status


class Refusal(enum.StrEnum):
    """The reasons this API refuses a request, as keys rather than sentences.

    A test asserting the sentence pins the wording, so rephrasing a refusal
    breaks tests that were never about the words. Naming the member and keeping
    the wording here means one edit moves both.

    A refusal carrying a value the caller supplied is not a member, since the
    text differs per call. Assert the interpolated value beside a stable
    condition instead.
    """

    INVALID_CREDENTIALS = 'Invalid credentials'
    OUTSIDE_CLIENT_SCOPES = "Route is outside this client's scopes"
    SCOPED_CLIENT_CLAIMS_AS_ITSELF = (
        'A service client may only hold, extend, release, wait on, resume, advance or fold a claim under its own client id'
    )
    SCOPED_CLIENT_WRITES_ITS_OWN_WORKLOGS = 'A service client may only write to a worklog it opened'
    SCOPED_CLIENT_FILES_ONLY_AS_INCOMING = (
        'Under slate.records.plan, a service client may only file an issue as incoming, under no parent, carrying no pin'
    )
    SCOPED_CLIENT_FILES_ONLY_A_CARRIED_PIN = (
        'Under slate.pins.carry, a service client may only file an issue as incoming, under no parent, '
        'pinned for the person pin_for names through the ref pin_via names'
    )
    SCOPED_CLIENT_ONLY_CLOSES = 'A service client may only close an issue not yet closed'
    # The fields it may set follow, from `SCOPED_PLAN_FIELDS` in `endpoints/issues.py`.
    SCOPED_CLIENT_ONLY_SETS_PLAN_FIELDS = "A service client's edit may only set an issue's"
    SCOPED_CLIENT_ONLY_PLACES_AN_IDEA = "A service client's edit may only set an idea's"
    SCOPED_CLIENT_ONLY_RECHECKS = (
        "A service client's recheck may only accept an incoming issue, complete or cancel one not yet closed, "
        'or rewrite its title and description, each in an update of its own'
    )
    SCOPED_UPDATE_FITS_NO_HELD_SCOPE = 'No one scope this client holds admits the whole update, so send what each admits on its own'
    SCOPED_FILING_FITS_NO_HELD_SCOPE = 'No one scope this client holds admits the whole filing'
    SCOPED_CLIENT_RELEASES_ITS_OWN = 'A service client may only release a claim it holds'
    SCOPED_CLIENT_RELEASES_A_WINDOW_WAIT_BARE = (
        "A service client may release another holder's claim that waits on a window only without step_finished, "
        'because only the holder says its step finished'
    )
    SCOPED_CLIENT_WRITES_WORKLOGS_AS_ITSELF = 'A service client may only start, finish or link a worklog under its own client id'
    SCOPED_CLIENT_LINKS_REFS_AS_ITSELF = 'A service client may only link a ref under its own client id'
    # The record and why the write's session does not hold it follow, from `api/claimed_records.py`.
    CLAIMED_RECORD_REQUIRED = "A claimed-record scope writes only on a record whose live claim the write's session holds, so not on"
    PERSON_PINS_THROUGH_THE_PIN_ROUTE = (
        'A person pins an issue with POST /issues/{id}/pin, which signs the pin as them, '
        "so only a service's filing carries pin_for and pin_via"
    )


def with_article(noun: str) -> str:
    """The noun after the article it takes, as `an idea` or `a pursuit`."""
    return f'{"an" if noun[:1] in "aeiou" else "a"} {noun}'


class NotFoundException(HTTPException):
    """Exception raised when a requested resource is not found.

    `resource_type` is the noun a person reads, so it is written as words:
    'issue label', not 'issue_label'. The CLI prints the detail verbatim to a
    caller who is stuck, and an internal spelling there names something they
    cannot look up or type.

    `near` is for a resource addressed by name: the names the reference most
    likely meant, said on the same line, since a name matches only in full.

    `held_as` is the kind of record that holds a number asked for as another
    kind, so `issue 1986 not found` says that #1986 is an initiative.
    `held_number` is that number where `resource_id` is a UUID, as a promoted
    idea's UUID names its initiative's or issue's row.

    `led_to` says where a redirect leads a retired number asked for as a kind the target is not,
    as `#4086 was folded into initiative #2356 on 2026-11-24`.
    """

    def __init__(
        self,
        resource_type: str,
        resource_id: str | int | UUID,
        logger: Any,
        near: Sequence[str] = (),
        held_as: str | None = None,
        held_number: int | None = None,
        led_to: str | None = None,
    ):
        logger.warning('resource_not_found', resource_type=resource_type, resource_id=resource_id, held_as=held_as)
        detail = f'{resource_type} {resource_id} not found'
        if led_to is not None:
            detail += f': {led_to}'
        if held_as is not None:
            number = str(resource_id).removeprefix('#') if held_number is None else held_number
            detail += f': #{number} is {with_article(held_as)}'
        if near:
            detail += '. A name matches only in full, and these come near it: ' + ', '.join(repr(name) for name in near)
        super().__init__(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


class UnauthorizedException(HTTPException):
    """Exception raised when authentication fails or access is unauthorized."""

    def __init__(self, reason: str, logger: Any):
        logger.warning('unauthorized', reason=reason)
        super().__init__(status_code=status.HTTP_401_UNAUTHORIZED, detail=f'Unauthorized: {reason}')


class ForbiddenException(HTTPException):
    """Exception raised when access to a resource is forbidden."""

    def __init__(self, reason: str, logger: Any):
        logger.warning('access_denied', reason=reason)
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=f'Access denied: {reason}')
