# Claims

A claim is a lease on one idea, initiative or issue. A pursuit holds no work,
so no claim holds one. A claim says who is working the record and until when. `slate claims` is the CLI, and the API serves it under
`/api/v1/claims`.

## A claim is a row of its own, kept after it ends

Each claim is a row in `claims` on a record number, so an issue and an
initiative are claimed the same way. A row carries:

| Column | What it says |
| --- | --- |
| `holder` | who holds it, signed the way a close is signed |
| `session`, `host`, `directory` | where the holder works, as the CLI found it |
| `started_ts`, `expires_ts` | when the lease began, and when it runs out |
| `ended_ts`, `ending`, `ended_by` | when and how it stopped, and who stopped it |

`session` references `agent_sessions`, the table of every agent session slate
has seen. A hold names it from `CLAUDE_CODE_SESSION_ID` when the CLI runs under
one, and the same row joins the session to its worklogs.

`ending` is a row of `claim_endings`. `released` is a holder or a person
letting go, `expired` is the lease running out first, `promoted` is an idea
becoming its initiative, and `adopted` is another session taking over the claim
of one that died. The rest name the closing status that the record reached.
`ended_ts` and `ending` are set together or not at all.

A claim holds no work, only the fact that someone is doing it. Whether an issue
is open or closed is its status. Whether anyone is working it is its claim. So
an issue has no `in_progress` status.

Ending a claim keeps its row. A record's claims are then its history of who
worked it. `GET /issues/{n}` answers them as `claims`, oldest first, and an
issue's `claim` is the one not yet ended.

## A hold opens a worklog, and the claim's ending ends it

Each hold opens a worklog on the record, named `<record>.<sequence>`, and the
answer names it as `worklog_opened`. The holder's session joins it. A claim's
`worklog` field carries the name. Every way a claim ends also ends its
worklog, at the same moment and with the same outcome, and the answer names it
as `worklog_ended`. When a release says its step is finished, the worklog's
outcome differs, as the next section says. An expired claim's worklog ends at
the claim's `expires_ts`. [worklogs.md](worklogs.md) covers the worklog itself.

## A release hands its step back unfinished, unless it says the step is done

`slate claims release <record>` ends the claim `released`. Its worklog ends
`released` too. `released` checks no step, because letting go says nothing
about whether the work is done. Two releases show why:

- A build coordinator releases at each phase's end, while phases are still owed.
- A person releases a dead session's claim to free its work.

Neither finished the step.

`slate claims release <record> --step-finished` says that the holder finished
the step. The claim still ends `released`. Its worklog ends `finished`, so the
step reads as checked. A holder passes it when it lets go with the step done,
such as a design session that hands preflight to a new session.

This is the split between ack and nack in an at-least-once work queue. SQS
deletes a done message, and makes a message handed back visible again.
RabbitMQ has `basic.ack` for done work, and `basic.nack` with requeue for work
handed back. So a release is the nack. `--step-finished` adds the ack to the
same write.

Where the claim ran out, the claim ends `expired`. `--step-finished` still ends
the worklog `finished`, because the holder's word on the work does not depend
on the lease. Without the flag, the worklog of such a claim ends `expired`.
That outcome checks nothing.

- *Rejected:* a bare release that checks the step, with `--unfinished` for a
  hand-back. Each caller that lets go partway would have to remember the flag.
  When one forgot it, the release would check an unfinished step. Nothing would
  show it.
- *Rejected:* advancing to the next step before a bare release. No step follows
  the last planned one. Each handoff would also leave behind an empty worklog of
  the next step.

The claim moves to a worklog that its holder's session starts or joins on the
record later, so `worklog` names the go under way rather than the one that the
hold opened. A reader matching a run's worklog against the claim's then finds
the step the holder is on.

## A move between steps is one write, and so is taking over a dead session's claim

`slate claims advance <record> --step <step>` moves the holder's claim to
another step of the record's life. In one transaction it ends the worklog that
the claim is on, opens one for `<step>` whose `follows` names the one ended, and
moves the claim and the caller's session into it. An open wait ends, as a
resume ends it. So nothing between two calls leaves the record unclaimed, or
its claim on a step that no worklog is open for.

| Move | The worklog it leaves ends as | Its step |
| --- | --- | --- |
| to a later step, or from a worklog naming none | `finished` | checked |
| to an earlier step | `moved_back` | unchecked, so the step reads as still to do |

`moved_back` is a worklog outcome and never a claim's ending, because the claim
goes on. The holder's own claim that ran out holds again for the request's
`minutes`, as an extend holds it, and the answer warns `claim_had_expired`.

`advance` answers 409 in each case where it would move nothing, naming the
command that would succeed, or the holder:

| Case | The refusal names |
| --- | --- |
| an idea | `slate ideas promote <record>`, which takes an idea to design |
| a closed record | `slate issues reopen` or `slate initiatives reopen` |
| no claim, or another holder's that ran out | `slate claims hold <record> --step <step>` |
| another holder's live claim | the holder and its expiry |
| the claim's open worklog already at `<step>` | `slate claims resume <record>` |

A pursuit holds no work, so `advance` answers it 422.

`slate claims adopt <record> --from <session>` takes over the claim of a
session that died. In one transaction it ends that claim `adopted`, which checks
nothing, and holds the record for the caller with a worklog of the same step,
whose `follows` names the one ended. A claim that ran out has already ended as
`expired` at its expiry, so it keeps that ending, and the caller still takes the
step.

A dead session may have finished its worklog by hand before it died. That step
is then done, and taking it again would move its check to the caller's worklog.
So where the claim's worklog has ended, adopt answers 409 unless `--step` names
the step to take. `--step` also overrides the step of an open worklog.

It answers 409 where the record holds no claim, or where by then a session
other than `--from` holds it, and 422 on a pursuit. Only a person adopts,
because only a person can tell that a session is dead. So no scope reaches the
route.

- *Rejected:* `slate worklogs finish`, `slate claims release` and the next
  hold, run in turn. Nobody holds the record between the release and the
  hold, and a session that dies between a finish and a start leaves a claim
  with no live step worklog.
- *Rejected:* releasing a dead session's claim and holding it again. Nobody
  holds the record between the two. The new hold's worklog also follows none.
  The chain of the claim's worklogs then breaks.

## A waiting claim still holds its record

The holder parks its claim with
`slate claims wait <record> --on <what> --kind <kind>`.
`slate claims resume <record>` clears the wait. Each wait is a row of `claim_waits`:
what the claim waits on, its kind, and when the wait began and ended. A claim answers its
open wait as `waiting`, and `slate claims list` prints it under the claim until
it clears.

Waiting changes nothing about holding. Readiness still reads the claim as live,
and a second holder is still refused. So a session starting cold tells parked
work from live work by `waiting`, never by a missing claim.

Only the holder waits or resumes. A record holding no claim, or another
holder's claim, answers 409, and so does waiting on a claim that ran out.
Waiting on something new ends the wait before it and names it as `wait_ended`.
Waiting on the same thing again warns `already_waiting`. Resuming a claim that
waits on nothing warns `not_waiting`. Ending the claim ends its open wait with
it.

A wait records the worklog that the claim is on as it begins, in
`claim_waits.worklog_id`. A worklog's read lists its own waits by that column.
So a claim that moves across every step leaves each step's waits on that
step's worklog, rather than every wait on the last.

Resuming puts the holder's session back in the claim's worklog, and so does
holding the record again. A session parks one claim and holds the next, so its
commits go to the second. Coming back sends them to the first again.

## A wait names what kind of thing answers it

`slate claims wait <record> --on <what> --kind <kind>` names the wait's kind,
one of the rows of `claim_wait_kinds`. `/vocabulary` serves them as
`claim_wait_kinds`, each with what it means:

| Kind | What answers the wait |
| --- | --- |
| `person` | a person, such as reading a design or answering a decision issue |
| `panel` | a queued panel of models |
| `advisor` | a queued advisor |
| `review` | a pull request's review round |
| `merge` | a pull request merging |
| `window` | a queued window run that opens the record's next session |
| `unstated` | the writer named none |

The words in `--on` stay free text, so a reader never matches them to tell a
wait on a person from one on a panel. The kind says it, so a count of the
waits on a person reads `kind` and never the words.

The API stores a wait sent with no kind as `unstated`, so a CLI from before the
kind still writes. A reader counts `unstated` beside `person`, because nobody
said that no person answers it. The CLI refuses a wait with no `--kind`. An
unknown kind answers 422 naming the known ones. An API from before the kind
drops `--kind` and stores the wait anyway, so the CLI exits non-zero where the
answer carries another kind than the one it sent. Waiting on the same words with
another kind ends the wait before it, as waiting on something new does.

`NeedsPerson` reads true only while the live claim waits on a `person` or an
`unstated` wait. `A_PERSON_ANSWERS` in `models/claim.py` names that answer for
every kind, and the code refuses to import while a kind lacks one. A wait of
any other kind reads `NothingAsked`, with a message naming the wait and its
kind. A kind that a newer release added reads true, because nothing has said
that no person answers it. So `slate show` tells a wait on an advisor from
a wait on a person.

## Only another holder's live claim refuses a hold

A partial unique index allows one unended claim per record. Two holds racing on
one record are settled by that index: the loser's insert fails, and it answers
409 naming the holder that won. Every write that decides from a record's
unended claim locks its row first, with `SELECT ... FOR UPDATE`. So two such
writes take turns, and the second reads the claim as the first left it. `POST /claims/next` holds the head of the ready
issues this way, moving to the next issue when it loses one.

That 409 is the only refusal of a hold on work. A pursuit holds none, so a
hold on one answers 422 before anything is taken. A hold goes through whatever
else it finds, and the answer carries a warning for each thing:

| Code | When |
| --- | --- |
| `already_held` | the holder already holds the record; the claim stays as it was |
| `record_closed` | the record is closed |
| `incoming` | the issue is incoming, so nobody has accepted it |
| `deferred` | the issue's deferral day has not come |
| `waits_on_event` | the issue names an outside event in `waits_on_event` |
| `shelved` | the initiative is someday, or the issue is shelved in one |
| `open_dependency` | a start edge waits on an unclosed issue, one warning each |
| `merge_held` | a merge edge waits on an unclosed issue, one warning each; the build may start |
| `initiative_waits` | the issue's open initiative waits on an open initiative or issue, one warning each |
| `open_children` | the issue has open children |
| `claimed_initiative` | another holder claims the issue's initiative, or an initiative whose plan holds the issue |
| `claimed_parent`, `claimed_child`, `claimed_dependent` | another holder claims an issue beside it |
| `claimed_issue_in_initiative` | another holder claims an issue in the plan of the initiative held |
| `claimed_overlapping_paths` | another holder claims an issue or a plan sharing a path with this issue, or with this initiative's plan, one warning each |

`WriteEffectCode` in `services/write_effects.py` holds every code, the hold
warnings under their own comment.

A neighbor that the same holder claims is not named, because a lead holding an
initiative and its issues is one actor working one plan.

Incoming, closed, blocked, deferred and event-waiting work are warnings rather
than refusals.
Each is a judgment that the holder can make with the fact in hand. A second
holder is not: two sessions editing one record collide.

## A live claim on an initiative takes its plan out of the queue

A coordinator holds the initiative it runs, and its workers hold the issues. So
`GET /queue` lists each ready issue to build in that initiative's plan under
`claimed`, with the initiative's holder as `holder` and the initiative as
`held_through`. The plan is what `for_record` reads: the initiative's open
issues and every open issue they wait on, in any initiative. Two plans sharing
an issue leave it with the earlier claim. `POST /claims/next` passes over the
same issues, unless the caller holds the initiative. Where that leaves it nothing
to hold, it warns `passed_over_plan`, naming each initiative, its holder and the
issues, in place of `nothing_ready`.

A row held this way has no claim of its own, so `holder` holds the initiative and
cannot extend or release the issue.

This is multiple-granularity locking, with the initiative claim as the
intention lock over the issue claims, except that it refuses nothing:

- **An explicit hold goes through and warns `claimed_initiative`,** because each
  of the coordinator's workers holds its issue under its own session. The warning
  names the plan's initiative, and the issue's own initiative too where another
  holder claims that.
- **Readiness ignores the claim,** so the issue reads ready and a worker's queued
  stage is not held by its coordinator's claim.
- **`for_record` keeps the plan in `queue` under its own initiative's claim,**
  because a coordinator reads its own plan there, and `GET /initiatives/progress`
  names the next issues of the plan. An issue of another initiative that another
  held plan keeps, by the earlier-claim rule above, still lists under `claimed`
  with that initiative as `held_through`. Otherwise two coordinators whose plans
  share it would both dispatch it.
- **An initiative's own issue stays in its `for_record` read** while it has no
  claim of its own, though a waiting initiative's earlier claim holds it for
  every other reader. The issue belongs to the plan being read, and the waiting
  plan only waits on it. A queued row names each other claimed plan that holds
  it too in `also_in_claimed_plans`, so the coordinator sees the overlap. Once a
  worker holds the issue itself, any other holder's hold answers 409.
- **A decision stays in `queue`,** because it waits on a person whoever
  coordinates.

A dead coordinator's plan comes back when its lease runs out, so a coordinator
extends the claim as it works.

## Nothing extends or ends a claim silently

Holding a record already held under the same name leaves the claim as it was,
and warns `already_held`. Only `POST /claims/{record}/extend` moves an expiry. A hold that
quietly extended would hide a second session running under the same name.

A write that ends a claim beyond the one it was asked about names it in
`side_effects`:

- `claim_ended` when completing or canceling an issue, completing or dropping
  an initiative, or promoting an idea ends its claim. The ending is the status
  reached, or `promoted`, and `ended_by` is who closed or promoted the record.
  A release names it only when it finds the claim had already run out, and
  ends it as `expired` rather than `released`.
- `expired_claim_ended` when a hold finds another holder's claim run out and
  ends it before starting its own.
- `worklog_ended` for the worklog of every claim that a write ends, a plain
  release included.
- `session_left_worklog` when a hold or a resume moves the holder's session out
  of the worklog it was in. That worklog keeps its state, and its claim, if it
  has one, keeps holding.
- `session_rejoined_worklog` when a resume, or a hold of a record that the
  holder already holds, puts the session back in the claim's worklog.
- `claim_moved_to_worklog` when the holder's session starts or joins another
  worklog on the record, or an advance opens one, and the claim moves to it.
- `wait_ended` when an advance ends the claim's open wait.

Deleting an issue, an initiative or an idea deletes every claim it has had,
live or ended. The answer names them as `claims_deleted`, and warns
`deleted_anothers_claim` when another holder's live claim was one.

Releasing a record that nobody holds changes nothing and warns
`nothing_to_release`. A person may release another holder's claim, to free work
a dead session left, and the answer warns `released_anothers_claim`.

## A claim that runs out frees its record at once

A claim's `state` is derived on every read, never stored:

| State | Means |
| --- | --- |
| `live` | unended, and its expiry is still ahead |
| `expired` | unended, and its expiry has passed |
| `ended` | ended, by any of the endings above |

Readiness reads only live claims, so an issue whose holder died reads as ready
the moment the lease runs out. The next write that finds the claim ends it as
`expired`, at its `expires_ts`, with no `ended_by`. History then says when
holding stopped, rather than when someone noticed.

The holder extending its own expired claim holds it again from now, and the
answer warns `claim_had_expired`.

An extend never moves an expiry earlier. A lease already running past
`--minutes` from now keeps its expiry, and the answer warns
`lease_already_longer`. So a coordinator that extends by a day each round
leaves a week-long lease on a parked claim alone.

## `--since` lists only the claims that read differently than they did at a time

`slate claims list --state all --since 10m --json` answers the claims that
moved, for a reader that keeps a copy of every claim. The API takes the instant
as `changed_since` and derives the answer from the audit trail, as the worklog
list does. [worklogs.md](worklogs.md) says why. It also says why a caller asks
from before its last read, what the `Slate-Changed-Since` header tells it, and
why it reads the whole list again after a restore.

| Part of the claim | What moves it |
| --- | --- |
| its own fields | any write to its row, such as an extend or its ending |
| `waiting` | any write to one of its waits |
| `worklog` | the claim moving to another worklog, or a fold renaming its worklog |
| record | any write to its record's title, name, status or kind |
| state | the claim running out, with no write |

## A service claims under its own client id

`slate.claims.hold` reaches the hold, extend, release, wait, resume and
advance routes, and the hold of the ready queue's head. No scope reaches
adopt. A scoped client acts on claims only
under its own client id, because its token says which service it is and
nothing says which of its workers acted. It releases only a claim that id
holds. `slate.records.read` reaches the claims list, so a service finds what it
holds with `slate claims list --holder <client id>`. A fold under
`slate.initiatives.fold` moves only the client's own claim on the folded
initiative, so naming another `holder` answers 403.

One release reaches past that. A scoped client may release another holder's
claim while the claim's open wait has kind `window`. A holder that parks its
claim on a window wait hands that claim's release to the queue, because a
queued window run answers the wait and no person does. So when the window ends
without opening its session, the queue's own login hands the record back
rather than leaving it held until the lease runs out. Only the holder can park
a claim on a window, so the holder opts in.

- **That release is bare.** Sending `step_finished` on another holder's claim
  answers 403, because only the holder can say that its step finished.
- **The handler reads the claim locked**, as a resume does. A resume that lands
  first ends the window wait, so the release that follows it answers 403.
- **Every other claim of another holder answers 403**, whether it waits on
  nothing or on another kind, `unstated` included.
- **The claim, its wait and its worklog end `released`**, each with the client
  id as `ended_by`, and the answer warns `released_anothers_claim`. A claim
  whose lease already ran out ends `expired`, with no `ended_by`, as any
  release of one does.

## A claimed-record scope writes only where the write's session holds the record's live claim

Three scopes let a worker write on the issue it carries and nowhere else:

| Scope | Route | Unclaimed scope that also reaches it |
| --- | --- | --- |
| `slate.claimed-record-comments.write` | `POST /comments` | `slate.comments.write` |
| `slate.claimed-record-documents.write` | `PUT /documents/{record}/{name}` | `slate.documents.write` |
| `slate.claimed-record-artifacts.write` | `PUT /artifacts/{record}/{name}` | none |

This is attribute-based access control. A write passes only where an attribute
of the caller matches one on the resource, as AWS IAM's condition keys compare a
request's tag with a resource's. Here `api/claimed_records.py` compares the
session that the write records with the session of the record's live claim. A
comment and a document name it in the body's `session`, and an artifact in the
`session` query value. Those are the values that the version or the comment
row records.

- **Only a client that reaches the route through a claimed-record scope alone
  is checked.** A person and a client holding the unclaimed scope write as
  before.
- **`Claim.is_live` decides whether the claim holds.** A claim that waits, as on
  a pull request's review round, still holds inside its lease. A claim whose
  lease ran out does not, until the worker holds the record again with
  `slate claims hold <record>`.
- **A write that names no session is refused**, because nothing ties it to a
  claim.
- **A second session under the same holder is refused.** Its hold answers
  `already_held` and leaves the claim's `session` as the first session's. Its
  refusal names the session that holds the claim.
- **A caller naming another session's id on purpose still passes.** slate knows
  no run to tie a token to.
- **`CLAIMED_RECORD_ROUTES` in `api/client_scopes.py` is the one table of
  these scopes**, and `SCOPE_ROUTES` takes its rows. Each route in it takes
  the `ClaimedRecord` dependency, and its handler calls `require` once it knows
  the record and the session. `create_api` refuses to start where a scope
  named `slate.claimed-record-*` sits outside that table, or where a route in
  it takes no `ClaimedRecord`. Either mistake would let the gate admit a write
  that nothing checks.

The refusal is a 403 with the record and the session beside the sentence:

```json
{
  "error": "Forbidden",
  "message": "A claimed-record scope writes only on a record whose live claim the write's session holds, so not on #6719: session b2 holds no live claim on it. slate-svc-fleet-runs holds its live claim in session a1.",
  "code": "claimed_record_required",
  "record": 6719,
  "session": "b2"
}
```

The CLI prints it as `claimed_record_required: <message>` and exits 1. It never
blames the token, because the API judged the record that the write names.

- *Rejected:* routing every worker write through fleet's daemon, which knows
  the run. It would also stop a caller that names another session on purpose.
  Each unclaimed write measured before this check was a plain CLI call made by
  mistake, which the session check already stops. So the daemon route costs
  more than those mistakes call for.
