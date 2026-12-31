"""The routes each client scope reaches, as (method, route template) pairs.

A `ScopedClient` reaches a route only when one of its scopes lists it here, and every other route
answers it 403. A template is FastAPI's with every router prefix included, so
`/api/v1/issues/{id}` covers every issue.
"""

from itertools import chain

from slate.api import API_PREFIX
from slate.api.oidc_auth import OIDCIdentity
from slate.api.oidc_auth import ScopedClient

# The issue update reads these to decide how far it narrows a scoped client's body.
ISSUES_CLOSE = 'slate.issues.close'
RECORDS_PLAN = 'slate.records.plan'
RECORDS_RECHECK = 'slate.records.recheck'
PINS_CARRY = 'slate.pins.carry'
# The route whose body `SCOPED_UPDATES` in `endpoints/issues.py` narrows for each scope reaching it.
ISSUE_UPDATE = ('PATCH', f'{API_PREFIX}/issues/{{id}}')
# The route whose body `SCOPED_FILINGS` in `endpoints/issues.py` narrows for each scope reaching it.
ISSUE_CREATE = ('POST', f'{API_PREFIX}/issues')
# The route whose body `SCOPED_IDEA_UPDATES` in `endpoints/ideas.py` narrows for each scope reaching it.
IDEA_UPDATE = ('PATCH', f'{API_PREFIX}/ideas/{{id}}')
# The worklog join reads this one to let a scoped client into a worklog it did not open.
WORKLOGS_OBSERVE = 'slate.worklogs.observe'
COMMENT_ADD = ('POST', f'{API_PREFIX}/comments')
DOCUMENT_WRITE = ('PUT', f'{API_PREFIX}/documents/{{record}}/{{name}}')
ARTIFACT_WRITE = ('PUT', f'{API_PREFIX}/artifacts/{{record}}/{{name}}')
# Every claimed-record scope's name opens with this, so `create_api` refuses one left out of `CLAIMED_RECORD_ROUTES`.
CLAIMED_RECORD_SCOPE_PREFIX = 'slate.claimed-record-'
CLAIMED_RECORD_COMMENTS = f'{CLAIMED_RECORD_SCOPE_PREFIX}comments.write'
CLAIMED_RECORD_DOCUMENTS = f'{CLAIMED_RECORD_SCOPE_PREFIX}documents.write'
CLAIMED_RECORD_ARTIFACTS = f'{CLAIMED_RECORD_SCOPE_PREFIX}artifacts.write'

# Commenting, writing a document's next version and writing an artifact's next version, each only on
# a record whose live claim the write's session holds, for a worker writing on the issue it carries.
# `api/claimed_records.py` refuses any other record with a 403 coded `claimed_record_required`. A
# client that also holds the route's unclaimed scope is not checked. `create_api` refuses to start
# where a route here takes no `ClaimedRecord` check.
CLAIMED_RECORD_ROUTES: dict[str, frozenset[tuple[str, str]]] = {
    CLAIMED_RECORD_COMMENTS: frozenset({COMMENT_ADD}),
    CLAIMED_RECORD_DOCUMENTS: frozenset({DOCUMENT_WRITE}),
    CLAIMED_RECORD_ARTIFACTS: frozenset({ARTIFACT_WRITE}),
}
CLAIMED_RECORD_SCOPES = frozenset(CLAIMED_RECORD_ROUTES)

SCOPE_ROUTES: dict[str, frozenset[tuple[str, str]]] = {
    # Every read of a record of any kind and of a pursuit's roadmap, of who holds which, of the documents, artifacts, comments and checks
    # on it, of the change feed and the upkeep passes over it, of the order records come due for a
    # check, of the work's totals, of each lane's forecast and each step's history, of which
    # plans share paths and each record's placed score by day, of the
    # focus and each pursuit's standing against it, of the weights in force and those applied
    # before, of the cost rates in force and each grouping of an initiative's issues priced at them,
    # of the estimate's constants in force and each set fitted before, and of the values each flag accepts. An issue in a
    # series often has no description of its own, so a reader judging it needs its initiative's.
    'slate.records.read': frozenset(
        {
            ('GET', f'{API_PREFIX}/changes'),
            ('GET', f'{API_PREFIX}/upkeep/pending'),
            ('GET', f'{API_PREFIX}/upkeep/passes'),
            ('GET', f'{API_PREFIX}/upkeep/passes/{{pass_id}}'),
            ('GET', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/brief'),
            ('GET', f'{API_PREFIX}/records'),
            ('GET', f'{API_PREFIX}/records/placed-scores'),
            ('GET', f'{API_PREFIX}/records/batch'),
            ('GET', f'{API_PREFIX}/records/{{number}}'),
            ('GET', f'{API_PREFIX}/records/{{number}}/changes'),
            ('GET', f'{API_PREFIX}/records/{{number}}/checks'),
            ('GET', f'{API_PREFIX}/checks/due'),
            ('GET', f'{API_PREFIX}/claims'),
            ('GET', f'{API_PREFIX}/comments'),
            ('GET', f'{API_PREFIX}/cost-rates'),
            ('GET', f'{API_PREFIX}/pursuits'),
            ('GET', f'{API_PREFIX}/pursuits/{{ref:path}}'),
            ('GET', f'{API_PREFIX}/pursuits/{{ref:path}}/roadmap'),
            ('GET', f'{API_PREFIX}/documents'),
            ('GET', f'{API_PREFIX}/documents/{{record}}/{{name}}'),
            ('GET', f'{API_PREFIX}/artifacts'),
            ('GET', f'{API_PREFIX}/artifacts/{{record}}/{{name}}'),
            ('GET', f'{API_PREFIX}/artifacts/{{record}}/{{name}}/versions/{{version}}/content'),
            ('GET', f'{API_PREFIX}/estimate-params'),
            ('GET', f'{API_PREFIX}/estimate-params/history'),
            ('GET', f'{API_PREFIX}/focus'),
            ('GET', f'{API_PREFIX}/focus/history'),
            ('GET', f'{API_PREFIX}/focus/usage'),
            ('GET', f'{API_PREFIX}/forecasts'),
            ('GET', f'{API_PREFIX}/ideas'),
            ('GET', f'{API_PREFIX}/ideas/{{id}}'),
            ('GET', f'{API_PREFIX}/initiatives'),
            ('GET', f'{API_PREFIX}/initiatives/{{id:path}}'),
            ('GET', f'{API_PREFIX}/initiatives/{{id:path}}/scenarios'),
            ('GET', f'{API_PREFIX}/initiatives/{{id:path}}/steps'),
            ('GET', f'{API_PREFIX}/initiatives/board'),
            ('GET', f'{API_PREFIX}/initiatives/board/text'),
            ('GET', f'{API_PREFIX}/initiatives/progress'),
            ('GET', f'{API_PREFIX}/initiatives/shared-paths'),
            ('GET', f'{API_PREFIX}/issues'),
            ('GET', f'{API_PREFIX}/issues/{{id}}'),
            ('GET', f'{API_PREFIX}/issues/{{id}}/steps'),
            ('GET', f'{API_PREFIX}/labels'),
            ('GET', f'{API_PREFIX}/labels/{{slug}}'),
            ('GET', f'{API_PREFIX}/queue'),
            ('GET', f'{API_PREFIX}/queue/board'),
            ('GET', f'{API_PREFIX}/repos/board'),
            ('GET', f'{API_PREFIX}/sessions/{{id}}'),
            ('GET', f'{API_PREFIX}/tags'),
            ('GET', f'{API_PREFIX}/tags/{{name}}'),
            ('GET', f'{API_PREFIX}/totals'),
            ('GET', f'{API_PREFIX}/vocabulary'),
            ('GET', f'{API_PREFIX}/weights'),
            ('GET', f'{API_PREFIX}/weights/history'),
            ('GET', f'{API_PREFIX}/worklogs'),
            ('GET', f'{API_PREFIX}/worklogs/current'),
            ('GET', f'{API_PREFIX}/worklogs/{{name}}'),
        }
    ),
    # Holding, extending, waiting on, advancing and releasing a claim, for a job holding a record
    # while an agent carries it through its steps. A hold opens the claim's worklog, and an advance
    # opens the next step's. The handlers let a scoped client act only under its own client id and
    # release only a claim that id holds. The one exception is a bare release of another holder's
    # claim while it waits with kind `window`, because a holder that parks its claim on a window
    # hands that claim's release to the queue. Adopting another session's claim is in no scope,
    # because only a person decides that a session is dead.
    'slate.claims.hold': frozenset(
        {
            ('POST', f'{API_PREFIX}/claims'),
            ('POST', f'{API_PREFIX}/claims/next'),
            ('POST', f'{API_PREFIX}/claims/{{record}}/extend'),
            ('POST', f'{API_PREFIX}/claims/{{record}}/wait'),
            ('POST', f'{API_PREFIX}/claims/{{record}}/resume'),
            ('POST', f'{API_PREFIX}/claims/{{record}}/advance'),
            ('POST', f'{API_PREFIX}/claims/{{record}}/release'),
        }
    ),
    # Starting, joining, linking, editing and finishing a worklog, for a job recording what its
    # agent did: the pull request it opened, the commit that landed. The handlers let a scoped client
    # act only under its own client id and finish only a worklog it opened.
    'slate.worklogs.write': frozenset(
        {
            ('POST', f'{API_PREFIX}/worklogs'),
            ('PATCH', f'{API_PREFIX}/worklogs/{{name}}'),
            ('POST', f'{API_PREFIX}/worklogs/{{name}}/join'),
            ('POST', f'{API_PREFIX}/worklogs/{{name}}/links'),
            ('POST', f'{API_PREFIX}/worklogs/{{name}}/finish'),
        }
    ),
    # Joining a session to a live worklog another client opened, for a job whose session commits
    # nothing, such as a pull request's reviewer. A join stamps a session's commits onto the
    # worklog, so this scope is for a session with none. Its tokens then land on the work it served.
    WORKLOGS_OBSERVE: frozenset({('POST', f'{API_PREFIX}/worklogs/{{name}}/join')}),
    # Reporting what an agent session spent, for a job whose agent reports its own usage. A
    # report names a session and carries no actor, so where it changes the session, the audit row
    # names the client.
    'slate.sessions.write': frozenset({('PUT', f'{API_PREFIX}/sessions/{{id}}/amounts')}),
    # Commenting on a record or a line of its document, for a job saying what its agent did, such
    # as the fix that merged before it closes the issue. A scoped client's comment is written as
    # its own client id.
    'slate.comments.write': frozenset({COMMENT_ADD}),
    # Writing a document's next version, for a job writing research or a plan on the record it
    # serves. Each write adds a version, so nothing a service writes overwrites what a person wrote,
    # and the version is written as its own client id.
    'slate.documents.write': frozenset({DOCUMENT_WRITE}),
    **CLAIMED_RECORD_ROUTES,
    # Setting and ending the focus, for a job applying a change of direction a person asked for.
    # A set ends the focus in force and writes the client id as who set the new one.
    'slate.focus.write': frozenset({('PUT', f'{API_PREFIX}/focus'), ('POST', f'{API_PREFIX}/focus/end')}),
    # Marking an issue or an initiative to be checked next, and withdrawing the mark, for a job
    # ordering the work that doubts an item still holds. A mark only moves the record up the due
    # order, so it writes nothing a person reads as the record's meaning.
    'slate.checks.request': frozenset(
        {
            ('PUT', f'{API_PREFIX}/records/{{number}}/check-request'),
            ('DELETE', f'{API_PREFIX}/records/{{number}}/check-request'),
        }
    ),
    # Closing an issue, for a job closing an issue whose fix merged. The update handler narrows the
    # body to the close of an issue not yet closed.
    ISSUES_CLOSE: frozenset({ISSUE_UPDATE}),
    # Accepting an incoming issue, completing or canceling one not yet closed with its reason or the
    # issue it duplicates, rewriting an issue's title and description, and adding a check, for a job reading
    # each record against the world. The update handler narrows the body to one of those three issue
    # changes, each alone. A check is signed by the client id.
    RECORDS_RECHECK: frozenset({ISSUE_UPDATE, ('POST', f'{API_PREFIX}/records/{{number}}/checks')}),
    # Filing an issue, setting the issue fields `SCOPED_PLAN_FIELDS` in `endpoints/issues.py` names,
    # placing an idea in a pursuit, adding and removing what an issue or an initiative waits on,
    # creating and updating an initiative, and moving an issue among its initiative's issues, for a
    # job ordering and specifying the work. A filing reads the vocabulary first, and an initiative
    # placed in a pursuit by name reads the pursuit for its number. The handlers narrow any other
    # issue update to those fields, an idea's to its pursuits, and a filing to incoming under no
    # parent, carrying no pin. An issue's or an idea's title and description stay out, because a
    # person and a worker read it as the record's meaning. An initiative's update is not narrowed, so
    # this completes, drops and describes one. Nothing here deletes a record.
    RECORDS_PLAN: frozenset(
        {
            ('GET', f'{API_PREFIX}/vocabulary'),
            ('GET', f'{API_PREFIX}/pursuits/{{ref:path}}'),
            ISSUE_CREATE,
            ISSUE_UPDATE,
            IDEA_UPDATE,
            ('POST', f'{API_PREFIX}/issues/{{id}}/rank'),
            ('POST', f'{API_PREFIX}/issues/{{id}}/dependencies'),
            ('DELETE', f'{API_PREFIX}/issues/{{id}}/dependencies/{{dep_id}}'),
            ('POST', f'{API_PREFIX}/initiatives'),
            ('PATCH', f'{API_PREFIX}/initiatives/{{id:path}}'),
            ('POST', f'{API_PREFIX}/records/{{ref:path}}/dependencies'),
            ('DELETE', f'{API_PREFIX}/records/{{ref:path}}/dependencies/{{dep_id}}'),
        }
    ),
    # Filing an issue pinned for the person who chose it first, for a job filing what that person
    # marked to come first, such as a capture marked now. The filing handler narrows the body to an
    # incoming filing under no parent that names the person and the ref that carried their choice.
    # The pin routes stay in no scope, so this pins only an issue that its holder files.
    PINS_CARRY: frozenset({ISSUE_CREATE}),
    # Filing an idea with its refs, for a job keeping a capture as an idea. It reaches no edit,
    # promote, fold or delete, so what becomes of the idea stays a person's call.
    'slate.ideas.write': frozenset({('POST', f'{API_PREFIX}/ideas')}),
    # Linking refs to an existing issue, initiative or idea, for a job recording what a record came
    # from, such as the inbox row that triage tracked behind it. The handlers refuse a scoped client
    # naming any linker but itself.
    'slate.refs.write': frozenset(
        {
            ('POST', f'{API_PREFIX}/issues/{{id}}/refs'),
            ('POST', f'{API_PREFIX}/initiatives/{{id:path}}/refs'),
            ('POST', f'{API_PREFIX}/ideas/{{id}}/refs'),
        }
    ),
    # Opening the one upkeep pass, renewing its lease, leaving the findings its agent judged, and
    # finishing it, for a runner and the agent it starts. The handlers let only the client that
    # opened a pass write under it. Undoing a pass is in no scope, because an undo is a person's
    # reversal.
    'slate.upkeep.run': frozenset(
        {
            ('POST', f'{API_PREFIX}/upkeep/passes'),
            ('POST', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/renew'),
            ('POST', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/leave'),
            ('POST', f'{API_PREFIX}/upkeep/passes/{{pass_id}}/finish'),
        }
    ),
    # Applying a weights file as the row in force, for a job that sets a deployment's declared cost
    # kinds and score weights from the file it keeps. Every earlier row stays.
    'slate.weights.write': frozenset({('PUT', f'{API_PREFIX}/weights')}),
    # Setting the cost rates that each price reads, for a job that pushes the warehouse's measured rates daily.
    # Every rate the push leaves out stays.
    'slate.cost-rates.write': frozenset({('PUT', f'{API_PREFIX}/cost-rates')}),
    # Judging what having an issue, initiative or idea done is worth per week, and how many issues an
    # idea's work would take, each with why, for an upkeep pass that scores each slot. A judgment
    # under a pass is stamped and undone with it.
    'slate.records.judge': frozenset({('PUT', f'{API_PREFIX}/records/{{number}}/benefit'), ('PUT', f'{API_PREFIX}/ideas/{{id}}/size')}),
    # Folding one initiative into another, for an upkeep pass merging two plans for one problem. The
    # handler refuses a service client an initiative holding a pitch or a design document.
    'slate.initiatives.fold': frozenset({('POST', f'{API_PREFIX}/initiatives/{{id:path}}/fold')}),
    # Sending named change events to the log collector again, for a job that finds them missing
    # downstream. A re-send writes nothing, and it carries the event's own id.
    'slate.changes.export': frozenset({('POST', f'{API_PREFIX}/changes/export')}),
}


def permits(scopes: frozenset[str], method: str, template: str | None) -> bool:
    return any((method, template) in SCOPE_ROUTES.get(scope, frozenset()) for scope in scopes)


def reaches_only_through_a_claimed_scope(caller: OIDCIdentity | ScopedClient, method: str, template: str | None) -> bool:
    """Whether a scoped client reaches the route through a claimed-record scope alone, so its write must sit on a claimed record."""
    return isinstance(caller, ScopedClient) and not permits(caller.scopes - CLAIMED_RECORD_SCOPES, method, template)


def reachable(scopes: frozenset[str]) -> str:
    """What `scopes` reach, so a refused client reads what it may call from the table that refused it."""
    reached = chain.from_iterable(SCOPE_ROUTES.get(scope, frozenset()) for scope in scopes)
    routes = sorted({f'{method} {template}' for method, template in reached})
    return f'they reach only {", ".join(routes)}' if routes else 'they reach no route'
