# Issues

An issue is a unit of software work, written for the agent that will do it.
`slate issues` is the CLI, and the API serves it under `/api/v1/issues/`.

## An issue's number is shared with every other kind of record

An issue's `number` is its row in `records`, which ideas and initiatives draw
from too. So a bare `#42` names exactly one record, and a commit message or a
conversation can cite it without saying which kind it is.
[records.md](records.md) explains the table.

`id` is the key. `number` is the handle a person or an agent types.

## The ready queue is derived on every read, never stored

An issue is ready when all of these hold:

- it is `open`, and nobody holds a live claim on it
- its not-before day, `deferred_until_date`, has arrived in the reader's calendar
- it names no outside event in `waits_on_event`
- no `start` edge waits on an unclosed issue
- its initiative, while open, waits on no open initiative or issue
- it has no open children
- it is not shelved: in a `someday` initiative with nothing outside someday
  depending on it

Every input to that test changes somewhere else. A blocker closes, a claim
expires, a day arrives, a child closes. A stored flag would be wrong the
moment any of them moved, so `services/issue_readiness.py` derives readiness
for every unclosed issue in one pass on each read. The API returns it as
`is_ready` and `is_blocked`, and every client filters on those rather than
re-deriving them.

**Readiness reads unclosed issues only, and the edges whose two ends are both
unclosed.** A closed issue blocks nothing and holds no place in the queue, and
closed issues accumulate without end. So a read costs what the open work costs,
however long the history. The partial index `idx_issues_unclosed` serves that
read, because a btree on `status` cannot serve `NOT IN`. A closed issue's view
still answers `child_count` and `is_autofixable`: `issue_views.child_counts`
counts the children of the issues in view, and
`IssueReadiness.is_autofixable` reads the issue's own columns.

**An initiative is ready when it is active, nobody holds a live claim on it, and
no open record it waits on holds its start.** Every wait holds an initiative's
start, as a `start` edge holds an issue's. An initiative has no `merge` wait. Its
read carries `is_ready` beside its claim and its `depends_on`, which the answer
derives from, on the default answer and under `status` in the resource answer
that `slate show --json` prints. `initiative_is_ready` in the same file derives
it, so a reader gating work on an initiative reads one answer, as it does for
an issue.

`GET /queue` lists the ready issues among every other kind of open work, in
the order to take it. `slate next` prints it.

`GET /issues` lists open work first in that order, then closed work, latest
first. `band` keeps the issues whose effective score is in one band, applied
before `limit`, and `slate issues list --band` sends it. A closed issue reads
`unscored`.

## `next` lists every kind of open work, each row with the step it asks for

A row is a record and what taking it means:

| Step | Row |
| --- | --- |
| `discuss` | an idea, which a promotion or a fold ends |
| `shape`, `design`, `preflight` | an active initiative, at the first of them it plans past its furthest checked step, whether or not it holds an unclosed issue |
| `decide` | a ready `decision` issue |
| `build` | any other ready issue, or a held initiative whose issues are being built or that has no step left to offer |
| `retro` | an active initiative that plans it, past its steps before building with no unclosed issue |

An initiative's step is the first step it plans past its stage, the furthest
step its worklogs checked, which [worklogs.md](worklogs.md) defines. These are
the worklog's own step names. So `slate next --step shape` is the work still to
think through, and `--step preflight` the work to check before agents build it
unattended.

`next` never offers a step the initiative marks as not planned, so `shape`,
`design` and `retro` appear only where planned. One marking `shape` and `design`
goes from `idea` straight to `preflight`. An initiative with no planned step
left and no unclosed issue is no row of its own. Held, it is listed in
`claimed` at `build`, so its holder still sees it.

`step` keeps one step's rows, so `slate next --step build` is the work that an
agent takes. A step never holds work back. An initiative offered `design` or
`preflight` is a row beside its open issues, which still list at `build`.
While an initiative waits on an open record, its planning row still lists, with
a `waits on #<n>` note, and its issues stay blocked. An initiative at
`build` is not a row of its own, because its issues are. That holds for one
past `preflight` with unclosed issues. It is listed only when held, in
`claimed`, at step `build`, so whoever holds it is seen beside the issues it
gathers. `repo`, `type`, `label`, `autofixable` and `free` read only issues, so
each leaves the ideas and initiatives out. `free=true` keeps the issues in no
initiative, and `free=false` those in one, so `slate next --free --autofixable`
lists the free work an unattended fix may take, in queue order. `tag` keeps the ideas and initiatives
carrying the tag, and the issues carrying it or in an initiative that does.
`pursuit` keeps the ideas and initiatives in the pursuit, and the issues of
those initiatives. A pursuit is never a row, because it holds no work.
`initiative` narrows to one initiative's rows.

Each row says its `kind`, `number` and `step`, and carries the kind's own read
as `record`. Its score fields say where it sorts:

- `score`, the placed score by which the row sorts: its slot's, or that of the
  slot of the issue that raised it. It is null for an unscored slot.
- `band`, the band of the record's effective score now, which views name and
  color the row by. A band moves as scores move. The row moves when an upkeep
  pass places its slot again. A row in a roadmap's current phase also moves as
  its phase advances, as focus usage shifts between pursuits, and as the
  roadmap's waits change.
- `score_inherited_from`, the record whose score the band reads, where that is
  not the record's own: its initiative, its parent, or the work waiting on it.

**Each row names what set its place, one hop back, as `placed_by`:**

| `placed_by` | The row sorts at |
| --- | --- |
| `own` | its own placed score, standing alone |
| `pin` | its own pin, standing alone |
| `initiative` | its initiative's slot, among that initiative's issues |
| `parent` | just ahead of its open parent, which `raised_by` names |
| `waiter` | just ahead of an issue depending on it, which `raised_by` names |
| `roadmap` | the current phase of its active pursuit's roadmap, ahead of every placed score |

An issue raised by a waiter names the waiter, and the waiter's own row names
what placed it. So in a pinned initiative, an issue names `waiter` where a
waiter's place sorts ahead of the initiative's, and `initiative` otherwise.
`pinned` says whether a pin stands behind the place at any hop.
`services/issue_readiness.py` derives `placed_by` in the walk that raises an
issue, outside the key that sorts it.

A live claim says someone is working the record, so a held record is listed
apart in `claimed`, by holder, whatever its readiness. A live claim on an
initiative lists the ready issues to build in its plan there too, and
[claims.md](claims.md) says what that holds and what it leaves alone. The rest
are `queue`, first row next. `limit` caps `queue` and never `claimed`.

**`GET /queue/board` is the queue a live view polls.** It answers every open
row of `GET /queue`, in its order, with `claimed` apart by holder. Each row
carries only what a board draws, and no `record`:

- `kind`, `number`, `title`, `step`, `score`, `band`, `score_inherited_from`,
  `pinned`, `placed_by` and `raised_by`, as `GET /queue` spells them
- an issue's `initiative`, in the same shape as on the issue's own read, and
  `repos`: an issue's repo, or each repo that an initiative's issues name
- `pursuits`: an issue's initiative's, else the record's own
- `slot`, the record whose slot holds the row's place: its own, its
  initiative's, or the slot of the issue that raised it, however many hops
  back
- on a queued row, `moves`: for `ahead` and `behind`, the record that a rank
  write names to move the row past the place beside it, and the rows that it
  passes, or the 409 that write would answer. An issue inside an initiative,
  or one a wait raises, moves, and a slot's row answers the 409. The rank
  write's own rule in `services/queue_moves.py` works each out, so a board
  makes the move it offers. A claimed row's is null.
- an initiative's `open_count`, an issue's `overlaps`, and a free issue's
  `ready_overlaps`
- on a claimed row, `holder`, `held_through`, and the claim's `expires_ts` and
  `waiting`. Where `held_through` names an initiative, its claim holds the
  row, so the expiry and the wait are that claim's.

It takes no filter and no `limit`, because a board counts, searches and cuts
the rows itself. Open work closes, so the open queue does not grow with use.
`services/work_queue.py` chooses each row of both reads, says where it sits and
what put it there, and places it, so the order has one owner. The board reads
only light columns and builds no `issue_views`, `initiative_views` or
`idea_views` row. Its queries do not grow with the rows.

`POST /claims/next` holds the head of the `build` rows under the same filters,
and the initiative's holder can also take its own plan's issues. `queued_issues`
selects and orders the issues for both, and `held_plans` says which of them a
held plan takes, so the preview and the hold cannot disagree on either.

**`for_record` reads one plan whole.** A coordinator taking a plan to done needs its issues and
everything they wait on, in any initiative or repo. `initiative` cannot answer that, because it
drops a dependency held elsewhere. So `slate next --for <record>` reads the transitive closure from
the record's open issues, as `bazel query 'deps(//target)'` reads a build graph. An issue waits on
what it depends on and on its children, and the walk stops at a closed issue. An issue in an
initiative that waits on an open record also waits on that issue, or on each open issue of that
initiative, because an initiative is finished by its issues. The rows include work
that is not ready yet, because that is the plan, and each names in `unblocks` which rows wait on it
directly. The CLI's default cap does not apply, since a cut plan reads as a smaller one.
The record's own claim moves none of its plan. An issue that another held initiative's plan keeps
lists under `claimed`, as [claims.md](claims.md) says, so its coordinator leaves it to that plan.

Each row of a plan also carries its `round`. Round 1 waits on nothing open. Each later round waits
only on rounds before it, so a round's issues can start at once. This is a topological sort by
levels, as a build system schedules each target once its inputs are built. A merge edge holds no
start, so it moves no round, as readiness reads it. The row's `merge_held_by` names it instead.
`slate next --for <record> --rounds` prints the plan grouped by round, each issue naming what it
starts after and what it merges after.

## A decision waits on a person, so it is decided rather than built

The `decision` type is the one type that changes what happens to an issue.
It needs a person to choose, and an agent that held one could only stall. So
`next` lists a ready decision at step `decide`, and `POST /claims/next`
refuses `type=decision` with 422. A person holds a decision by naming it.

The other types are `bug`, `feature`, `task` and `chore`. They differ only in
what they say about the work, and `task` is the default.

## A dependency holds the work's start, or only its merge, until the other issue closes

A `start` edge from A to B says A cannot start while B is open. It never means
related, or better done after. Work that only touches the same code names the
same paths instead, and the hold warns.

- **A gate on going live sits on the issue that goes live.** The issue that
  deploys depends on its review. The work building it does not, so the work
  starts while the review waits.
- **A question only a person can answer is a `decision` issue the work depends
  on.** The decision then takes the score of the work it gates, so `next`
  lists it at step `decide` just ahead of that work. A question written into
  the description instead blocks nothing, and an agent reaching it can only
  stall.
- **The description is the issue's current state.** A correction rewrites it,
  and a comment keeps the history of when and why.

### A merge edge lets the work start and holds only its merge

Some work builds against what already exists, and only its merge or its switch
has to follow the other issue. `slate dependencies add <issue> --depends-on
<issue> --holds merge` records that. Each edge's `holds` is `start` or `merge`.
`start` is the default.

- **A merge edge leaves the dependent ready.** Readiness counts only `start`
  edges, so `is_blocked` and `blocked_by` leave it out, and `next` lists it.
- **The issue's read names each open merge hold.** `merge_held_by` lists each
  unclosed issue that a merge edge waits on. Each entry of `depends_on` and
  `blocks` carries its edge's `holds`, and the `initiative` of the issue it names
  with that initiative's status. `show` prints the hold on the status
  line, and `next` and `issues list` beside the title.
- **What merges reads it, and slate refuses nothing.** slate never refuses a
  merge. Whatever merges the dependent's pull request is expected to wait while
  `merge_held_by` is non-empty. A hold on such an issue warns `merge_held`
  rather than `open_dependency`.
- **The hold ends when the other issue closes, not when its release is live.**
  slate knows nothing of releases. Where the merge must wait for that release
  to run, whatever merges the pull request keeps that wait itself.
- **It counts as a dependency everywhere else.** It lends its score, brings a
  someday issue into the queue, joins `next --for`'s closure, and closes a loop
  on write. The dependent finishes only once the other issue closes.
- **Only an issue's edge takes it.** Every issue in an initiative is blocked by
  the initiative's wait, so the wait has no one merge to hold. The API answers
  422 to `holds: merge` on it.
- *Rejected:* a separate `slate merge-holds` verb. It splits one relation across
  two commands.
- *Rejected:* `--soft`. It does not say what waits.

### An initiative waits on an initiative or an issue, and holds back every issue in it

A plan that starts after another plan says so with an edge from the initiative:
`slate dependencies add <initiative> --depends-on <record>`. While the waiting
initiative and the record it names are both open, every unclosed issue in the
initiative reads `is_blocked`. An initiative is open until it is finished, so a
someday initiative counts as open. An issue is open until it closes. A finished
initiative's wait holds nothing, as a finished initiative lends no score.

- **`POST /records/{ref}/dependencies` writes either kind's edge.** The server
  reads which kind `ref` names, by number, UUID or an initiative's name, so no
  client guesses it. `/issues/{id}/dependencies` still writes an issue's edge.
- **The issue's read says what blocks it.** `blocked_by` lists each open record
  holding it back now, whatever the cause, and is empty exactly when `is_blocked`
  is false. An entry that its initiative's wait holds names that initiative in
  `through_initiative`. `initiative_waits_on` lists every record that an
  unclosed issue waits on through its initiative, open or closed, as
  `depends_on` lists every dependency. The initiative's read lists `depends_on`,
  and each record's read lists the `waiting_initiatives`.
- **A loop through any mix of edges is refused on write.** An initiative waits on
  its unclosed issues, since it is finished by them, and each of them waits on
  what the initiative waits on. So an initiative waiting on one of its own issues
  leaves that issue waiting on itself. Moving an issue into an initiative or
  reopening one is checked the same way, as is a dependency or a parent that
  would close a loop through an initiative. The refusal prints the loop. Each
  check holds one advisory lock until its write commits, so two writers each
  adding half of a loop cannot both pass.
- **The wait lends no score.** An issue raises what it depends on, but an
  initiative's wait leaves the order of the work it waits on alone. Each plan's
  judged benefit places it.
- **It brings no someday work into the queue.** A wait on a someday initiative
  blocks the waiting one's issues and leaves the someday issues shelved.

`initiative_dependencies` keys the waiting end on `initiatives.id`, as an issue's
edges key on `issues.id`, and the waited-on end on `records.number`, because that
end may be either kind. The API refuses an idea there.

- *Rejected:* one table of edges over `records` for every kind, replacing
  `issue_dependencies`. Every existing edge would move, the API one release
  behind reads the old table during a rollout, and it would admit an issue or an
  idea waiting on an initiative, which nothing needs.

## A someday initiative holds planned work until active work needs it

An initiative is `someday` when its work is planned and nobody has taken it
on. A thought not yet worked out is an [idea](ideas.md) instead. A someday
initiative's issues are captured in full, but the ready queue leaves them out,
so no agent takes work that nobody chose. Reopening the initiative makes them ready. Moving one issue
into an active initiative takes that one alone.

An issue outside someday that depends on a someday issue, directly or through a
chain, has chosen it. That someday issue enters the queue just ahead of the
dependent and stays in its initiative, because it belongs with that idea while
something more valuable needs it first. Closing the dependent shelves it again.

`someday` is neither active nor terminal. It lends no score, and like a
closed initiative it gives up its name, so an active one may take it.

## Work set aside keeps its repo and a lower benefit, and a defer date is a day someone named

An issue set aside for now keeps its repo, and its benefit is judged again
lower. The next upkeep pass places it further down, and it comes back up when
someone works in that repo. Inside an initiative it sorts in the initiative's
slot, so where it is all that is left of its initiative, the initiative's
benefit is judged again instead. A `--deferred-until` date that nobody chose is
a false fact in the queue, so it is set only to a day a person named.

An initiative placed behind another stays active. Judging its benefit lower
places it later at the next upkeep pass, and `slate dependencies add
<initiative> --depends-on <other>` blocks its issues until the other closes.
Shelving it to `someday` instead takes it out of the queue entirely.

## An issue waits on an outside event until whatever watches the event clears it

Some work cannot start before something happens outside slate: a vendor ships a
release, an alert first fires, a trial period ends on evidence rather than a
day. A dependency names another issue and a defer date names a day, and neither
names that. So an issue names the event in words:

```bash
slate issues edit 2715 --waits-on-event "the first Flux alert files an inbox row"
slate issues edit 2715 --waits-on-event ""    # the event happened
```

- **While `waits_on_event` holds text, the issue is not ready.** Its `Ready`
  condition reads `WaitsOnEvent` with the event as its message. `next` and
  `POST /claims/next` leave it out, and `issues list` prints the event beside
  its title. It does not count as blocked, as a deferred issue does not.
- **A hold that names the issue goes through and warns `waits_on_event`.** A
  person who knows the event happened can take the work and clear the field
  after.
- **slate reads no event.** It runs no command and polls nothing. Whatever
  watches the event ends the wait by sending the field empty, and a blank value
  stores null. That is a Kubernetes scheduling gate: the scheduler skips a gated
  pod, and a controller outside it removes the gate.
- **A service ends a wait under `slate.records.plan`.** The field is one of the
  plan fields, so a job that watches an event can clear it without a person.
- **The audit trail holds who set and cleared each wait, and when.** So the
  wait is a column on the issue rather than rows of its own.
- **An initiative's progress counts the issue as `awaiting_event` unless a
  claim, a block or a deferral counts first.**
- **A fleet reminder is the watcher.** `fleet reminders create --check '<shell
  line>' --when "<words>" --about slate/<n>` runs the check that reads whether
  the event happened, and names the issue. When that check is met, the fleet
  daemon clears the field on each issue that the reminder is about, as fleet's
  `docs/reminders.md` says. Only a wait that no reminder watches is cleared by
  hand.
- *Rejected:* a check command stored on the issue and run by slate. A stored
  shell line runs wherever its runner does, with whatever that runner may
  reach, and a scheduler that already walls such a runner exists outside slate.
- *Rejected:* a waiting claim. `slate claims wait` parks a claim that a holder
  keeps alive, and an event weeks away has no holder.

## An issue reaches an unattended fix only where it and every record above it say `autofix: true`

An unattended fix is a commit that nobody reads before it lands. Two kinds of
work must stay out of one. A step of a larger design would land alone, out of
the design it belongs to. That design is an initiative, or a parent issue split
into children. A standalone issue may need a person, or someone may simply
want to do it themselves.

Issues and initiatives each carry `autofix`. When an issue is in no initiative
and under no parent, its filer has to choose. A create that sends neither true
nor false answers 422. The filer has just read the problem, so the choice costs
it nothing, while a judge deciding later costs a model call per issue. The bar
for true is the fix judge's four conditions:

- one small commit per repo carries the whole issue
- something written decides the change
- a test or command shows it holds
- nothing needs a person

fleet's triage and fix runs file false, because each files an issue only once
it found the work too large for a fix. An issue in an initiative or under a
parent may leave it out and starts false, because the record above it holds it
anyway. An initiative starts false unless its creator opens it.

An issue, open or closed, is autofixable when it says true and none of its
initiative and its unclosed parent says false, and the parent is read the same
way up the tree. That is derived on every read with readiness and returned as
`is_autofixable`. So an issue filed later into an initiative that says false,
or under such a parent, is kept out whatever it says itself.

`autofix` says nothing about whether an issue is ready. A session reads the
whole queue with `slate next`. `slate next --step build --autofixable` is the
queue for an unattended fix, and is `GET /queue?step=build&autofixable=true`.
The filter is named for `is_autofixable`, the derived fact it reads, the way
`blocked` reads `is_blocked`. `autofix` stays the stored setting.

The flag is a veto that the reader asks to honor. A hold by number takes an
issue whatever its flag says, and a fixer narrowing further, by type or repo,
does so on its own side. An API that does not know the filter ignores it, so
`slate issues list` refuses any row under `--autofixable` whose `is_autofixable`
is missing or does not match. `slate next` and `slate claims hold --next
--autofixable` need no such check, because every API serving `/queue` and
`/claims/next` reads the filter.

Neither status nor someday carries this. Status says where the work is in its
life, and someday means nobody has taken the work on.

## An incoming issue waits outside the queue until someone accepts it

An issue filed as `incoming` sits outside the ready queue until someone
accepts it as `open`. A hook, a script or a job files there, so a capture sent
three times waits as three incoming issues rather than entering the queue three
times. Work noticed in passing is filed there, with
`discovered_from` naming the issue it was found during. It is recorded without
jumping ahead of work that someone chose. `slate issues create` fills `discovered_from`
with the issue the session's worklog is on, so the link costs a session nothing.
A retrospective then reads an initiative's trailing fixes as the issues
discovered from its own.

An incoming issue that nobody holds heads the order in which records come due
for a check, until a check reads it. `checks.md` gives that order and what is
never due. A scheduled job holding `slate.records.recheck` reads each incoming
issue as it comes due, then accepts or cancels it. That scope accepts only an
issue still incoming, so a second accept is refused.

## Order is a person's pin, then a roadmap's current phase, then the placed score, then each initiative's work together, then rank

A pin puts a record ahead of every score. [Its own section](#a-pin-holds-a-record-above-every-score-until-it-is-lifted-or-the-record-closes)
says what it reaches. Below the pins, the current phase of each active
pursuit's roadmap comes first, then the placed score decides.

The queue is a list of slots, and `services/issue_readiness.py` derives each
issue's place in it on every read. A slot is one of:

- an active initiative, with each issue in it that does not stand alone
- an idea, or an active initiative with no unclosed issue
- an issue in no active initiative, a pinned issue, or an issue placed above
  its initiative

Slots sort by the score an upkeep pass last placed on them, highest first.
[weights.md](weights.md) says how a score is reached, and that a pass places a
slot again only once its score moves past `replace_threshold`. So a band moves
as scores move, and the score's order moves only when a pass places a slot. Outside
a roadmap's current phase, a slot that no pass has scored sorts after every scored
one, oldest first, by number.

Inside an initiative, its issues sort by their own rank. So an initiative's
work runs together, and the initiative's placed score decides where all of it
falls. Each issue in the slot takes the initiative's score. `slate show` still
prints the issue's own.

**When an issue's own score is higher than its initiative's placed score, the
issue leaves the slot.** It stands alone at its own score. In the slot it would
wait behind every slot scored between the two, though it pays back sooner than
its plan. An upkeep finish makes the call. The finish writes each issue in the
slot at the slot's placed score. It writes each issue that leaves at its own
score, whatever the threshold. So `slate next` reads the call from the two
placed scores. The issue leaves or returns only when a pass places it. Its
`placed_by` reads `own`, and a hand move answers 409, as any slot's does.

**A slot whose record is in the current phase of an active pursuit's roadmap
sorts ahead of every other unpinned slot.** The current phase is the lowest
one holding an open record, so once its records close, the next phase's come
up. A record in a later phase, or in a `someday`, completed or dropped
pursuit's roadmap, sorts by its placed score as any other does. An issue in an
initiative never sits in a roadmap, so it takes its initiative's place. Its row
reads `placed_by` `initiative`, and the initiative's own row and a free
issue's read `roadmap`. Among the current phases, two terms order the slots
before the placed score:

- the focus factor of the roadmap's pursuit, highest first, as `slate focus`
  reads it, so the focus shares order two pursuits' current phases
- the open records of the same roadmap waiting on the slot's record, at any
  depth, most first, so the record unblocking the most later work comes first

The terms sort in order, as a tuple, never as a weighted sum. The waiter count
follows list scheduling's most-successors-first rule.
`services/roadmap_queue_places.py` derives the three terms on every read. With
no roadmap set every slot reads off the roadmap, so the order is the placed
score's alone.

So a record's place is its pin, then whether its slot is in a roadmap's
current phase, then that pursuit's focus factor, then the roadmap's records
waiting on it, then whether its slot is scored, then the slot's placed score,
then the slot's number, then its rank inside its initiative, then a blocker's
place ahead of what waits on it. `QueueKey` in `services/issue_readiness.py`
holds the order.

An issue something waits on sorts just ahead of the earliest issue waiting on
it, at any depth. A blocker is waited on by its dependents, and a child by its
parent. So it comes up before the work it gates, wherever that work sits.
`issue_waiters` gives those edges to the order and to the score alike, so a
blocker's score is the most valuable among what waits on it. That is priority
inheritance, from scheduling. Without it a blocker with no benefit judged waits
at the bottom while the valuable work it gates sits at the top, hidden because
it is blocked.

```text
pinned     issue 51
3.2 week   initiative 12 ── issue 40 (rank 3) ── issue 44 (rank 9)
2.6 week   issue 45, in initiative 15 and judged above it
2.0 week   issue 52, in no initiative
0.7 month  initiative 15 ── issue 41 (rank 4) ── issue 43 (rank 8)
unscored   idea 60, then idea 61
```

`rank` lives on `records`, as a float, the way Linear's `sortOrder` is. A new
record goes one past the last, placed by the `records_rank_at_end` trigger, so a
new issue lands at its initiative's tail. A move takes the midpoint of its two
new neighbors, so it writes one row. When a move would leave a gap smaller than
`MIN_GAP` in `services/fractional_rank.py`, every rank is renumbered to whole
numbers in its current order. `number` breaks a rank tie, because it is issued
in creation order and never repeats.

`POST /issues/{id}/rank` places an issue directly before or after another,
through one rule in `services/queue_moves.py`:

- An issue inside an initiative moves only among that initiative's issues.
- A slot never moves by hand, because its placed score places it. Its move
  answers 409, naming the two ways it does move: its benefit judged again,
  which the next pass places, and a pin.
- An issue sorting ahead of what waits on it moves with that, so it is placed
  only beside another issue sorting there.
- A record that has no place in the queue neither moves nor is moved beside:
  a closed issue, a someday or finished initiative.

A move that would land anywhere but beside the record named answers 409,
saying why.

- *Rejected:* a rank write on initiatives and ideas. Every one of them is a
  slot, and the placed score orders slots, so neither kind has a rank route
  rather than one that refuses every call.
- *Rejected:* keeping an issue whose own score beats its initiative's inside
  the slot. Its plan's lower score would hold back work that pays back sooner.

## A pin holds a record above every score until it is lifted or the record closes

`slate issues pin`, `slate initiatives pin` and `slate ideas pin` are the one way
a person places work over its score. A pin is a term ahead of the score in the
sort key, so pinned records still sort among themselves by score, then rank.
`slate next` says `pinned` on each row a pin put there, and `pinned` in its JSON
says the same. `pinned_ts` is set only on the record a person pinned. `slate
initiatives list` sorts by the same term, so a pinned initiative lists first,
named `pinned` rather than by its band. `slate show` names the pin beside the
band.

```text
pinned    issue 51
          initiative 12 ── issue 40 ── issue 44
3.2 week  initiative 15 ── issue 41
unscored  idea 60
```

- **An initiative's pin brings all its issues.** A pinned issue inside an
  unpinned initiative stands alone at its pin.
- **What a pinned issue waits on sorts just ahead of it**, taking the pin with it,
  by the same rule that raises a blocker.
- **Only a person chooses a pin.** A person sets one through the pin routes,
  which no scope reaches, so a scoped client answers 403 there. An automated
  order can then never pin its own favorite. A token belongs to a person
  whichever session holds it, so `pinned_session` names the agent session that
  sent it, where one did, beside `pinned_by`.
- **A service's filing may carry a pin that a person chose first.** When a
  person marks work to come first, such as a capture marked now, the service
  filing it sends `pin_for` with that person and `pin_via` with the ref that
  carried the choice, such as `capture/<id>`. `slate issues create --pin-for
  --pin-via` sends the pair. Only the `slate.pins.carry` scope admits it, and
  that scope files nothing else. `slate.records.plan`, the scope of a job
  ordering the work, files no pin. `pinned_by` names the person, `pinned_via`
  names the ref, and the audit trail names the service as the actor. The
  issue still files as `incoming`. Once accepted, it heads the queue at the
  person's pin, without waiting for a score. A filing sends both fields or
  neither. When a person's filing sends them, it answers 403, because the pin
  route signs a person's pin as them. `slate show` adds `via <ref>` to the pin,
  and `slate next` notes `pinned via <ref>` on its row.
- **A pin ends with the record.** Closing an issue, or finishing or shelving an
  initiative, clears it and answers `pin_cleared`. A promotion keeps the pin on
  the number, and promoting into `someday` clears it as shelving does.
  Reopening restores no pin.
- **A record that the queue would not show is refused with 409:** a closed
  issue, an issue in a `someday` initiative, and an initiative that is not
  active.
- **A move across the pin answers 409.** Pinning or unpinning is what moves a
  record past that line.

## Who is working an issue is its claim, never its status

An agent takes an issue by holding a claim on it, and `next` lists what someone
holds apart, under its holder. A claim is a lease on a record of any kind, kept
after it ends. [claims.md](claims.md) gives the model: the one refusal, the
warnings, and how a claim expires and ends.

## An issue's footprint names each repo its change reaches and the paths in each, so a hold sees work on the same code

An issue's `footprint` is a list of members, one for each repo its change
reaches. A member holds the `paths` the change makes in that repo, from its
root. `joined_by` is `declared` for a member that a write named, or the sha of
the commit whose link added it, and `joined_ts` is when it joined.
`is_declared` is true for a declared member, and a client reads it rather than
comparing `joined_by`. Declared members come in the order a write named them,
and a member that a commit adds goes after the last one held. Each row is a row
of `footprint_members`, and its `position` holds that order.

Every answer carrying an issue carries `footprint`, and a create, an update or
an idea's promotion to an issue names its repos there. An update's `footprint`
replaces every member, whoever added it, and `footprint_member_left` names each
repo it removes. A body naming `repo` or `paths` answers 422 with a message
naming `slate update`, because only a CLI from before `footprint` sends them.
Where an answer names one repo for an issue, as the plan board and a
resource's `identifiers` do, it is the first declared member's, the repo a
person listed first.

In the CLI, `--repo` repeats, and `--path` names its repo as `<repo>:<path>`
wherever two or more repos are declared. A bare path goes to the one declared
repo, and is refused among two, because it names neither. Every write sends
`footprint` alone, one repo or many. `issues edit` counts declared members as
the API does, and sends the whole footprint, because the API removes each
member that it leaves out. So a commit's member that stays goes in it, and
the API then counts that member as declared. `--repo` names the whole set, so
a commit's member that it leaves out is removed. A `--path` naming a commit's
member declares it.

`GET /issues` narrows by footprint too. `repo` with one or more `path` keeps
the issues whose member on that repo names a path meeting one of them, by the
rule in `services/issue_paths.py`. The filter leaves out a member that names no
path. Without `repo`, a `path` answers 422, because a path means nothing
outside its repo. `slate issues list --repo fleet --path audit/findings/rows.go`
reads it.

Five `slate issues` verbs carry a change across its members, each through
dotfiles' `worktree forest`. `start` holds the claim at step `build`, unless
this session holds it, and lays out the workforest: a worktree of each
member's registry checkout under one root, all on a branch named for the
issue's title. The root's `.footprint.json` carries the issue's number as its
label, and the other verbs find the forest by it. `diff`, `push` and `land`
each read the members in the order that `worktree forest order --json` prints.
dotfiles keeps that record's shape, and the shape of `worktree forest pins
--json`, as `schemas/worktree-forest-<verb>.schema.json`. `diff` prints each
member's commits as one diff, each path named `<repo>/<path>`. `push` runs
`worktree forest push`, then reads from git which branches origin holds. It
opens or updates one pull request for each member holding commits, and links
it to the issue's worklog. With `--draft`, each new pull request opens as a
draft. A body opens as the issue's description, then a line
for each member's pull request where more than one member holds commits, then
a line `Opened by Claude Code session <id>.`. fleet's `ownPullRequest` passes
a run's hand-off on a pull request whose body names the run's session. A later
`push` rewrites only the member lines, and adds its session's line where the
body lacks it, so a section that a session wrote in the body stays. `review`
finds each member's open pull request on the forest's branch and runs
`fleet agents pr-review dispatch --issue <n>`. fleet's daemon reads the same
pull requests from the links `push` made, runs one round over all of them, and
records it as the issue's `round-<k>` document, of kind `review-round`. That
kind keeps a round's record apart from a phase's `review`. `land`
merges the members in order and links each landing. The issue's `Lands:` line
picks the route. A pull request merges through gh as a merge commit, and
`main` lands every branch through `worktree forest land`, then reads from git
that origin's default branch holds each member's head. Where the `Lands:` line
asks for a review round, a pull request merges only once a finished
`review-round` document on the issue names it in `fields.pull_requests`. A
round on the bare pull request records itself as a comment opening with
`<!-- pr-review-round `, and that comment passes it too. A member's pull request is the one the issue links on the
forest's branch, else an open one there. A merged pull request that the issue
does not link came from an earlier branch of the same name, and stays as it
is. Each verb reconciles, so a second run changes nothing, and a run that stops
partway leaves what it did linked for the next run to finish.

A Go member's pin trails its library where its `go.mod` requires the module
at a commit whose source for the module differs from the library's merged
head. The source is the module's own directory, less each module nested in it,
and a version that git cannot name trails too. `land` reads that verdict from
`worktree forest pins --against <library>=<merged head>`. `worktree forest
push` re-pins a requirement by the same test, so the next `push` moves each
pin that `land` refuses. `pins` reads the member's tree, and GitHub merges
the pull request's head. So `land` first refuses a Go member whose tree stands
at another commit than that head.

| Verb | Case | Prints | Exit |
| --- | --- | --- | --- |
| `start` | the issue holds no member | `<n> has no members; add one with slate issues edit --repo` | 1 |
| `start` | the forest stands, and a member joined since | `added <repo> to <root>` on stderr, and the root | 0 |
| `start` | another issue's forest holds the title's slug | `<root> holds the forest labeled <m>, and <n>'s title slugs to the same name; retitle <n>, or drop that forest`, and no claim held | 1 |
| `diff` | no member holds a commit | nothing | 0 |
| `diff`, `push`, `land` | a member has no tree | `<repo> has no tree in <root>; run slate issues start <n>` | 1 |
| `diff`, `push`, `land` | the forest holds a member with commits that the footprint leaves out | `<repo> holds <k> commit(s) in <root>, and <n>'s footprint leaves it out; name it again with slate issues edit <n> --repo, or drop its commits` | 1 |
| `diff`, `push`, `land` | `worktree forest order --json` prints no JSON record | `worktree forest order printed no JSON record: <why>` | 1 |
| `diff`, `push`, `land` | its record carries a `schema_version` other than 1 | `worktree forest order printed schema_version <k>, and slate reads 1` | 1 |
| `push` | a push answers 403 | `<pushed> pushed; <repo> refused: not in this run's reach; the coordinator declares it and dispatches again` | 1 |
| `push` | no member holds a commit | `nothing to push` | 0 |
| `push` | a member's linked pull request has merged | `<repo>#<k> merged, so nothing to open` | 0 |
| `review` | no member holds an open pull request on the forest's branch | `<n> has no open pull request; run slate issues push <n>` | 1 |
| `review` | fleet's dispatch fails | the dispatch, and how fleet exited | 1 |
| `land` | a pull request's merge state is not `CLEAN` | the member, its pull request, the state, and each member merged before it | 1 |
| `land` | the issue lands through a round, and neither a finished round document nor a round comment names a pull request | the member, its pull request, `no review round has finished on it`, and each member merged before it | 1 |
| `land` | a Go member's tree is not at its pull request's head, while a library it requires has merged | `<repo> stands at <sha12>, and its pull request's head is <sha12>; run slate issues push <n>` | 1 |
| `land` | a Go member's pin trails its merged library | `<repo> pins <module> at <version>, behind <library>'s merge; run slate issues push <n>` | 1 |
| `land` | every member has merged | `already landed` | 0 |
| any | slate gives no answer | the request, and why no answer came | 4 |

- *Rejected:* an `--order` flag on `land`. The members' manifests are the one
  source of the order, so a pair that no manifest joins lands in the
  footprint's order.

A commit link with a repo grows its issue's footprint, as
[worklogs.md](worklogs.md) says. A growth writes no later estimate, because a
build's own commits would otherwise move its estimate mid-build. An edit
through the issue routes that changes the footprint writes one.

A directory covers everything under it, the way a git pathspec without
wildcards does. Two paths overlap when they are equal or one is a directory
holding the other. Two issues overlap when they share a repo and any of their
paths in it do.

A plan's paths are those of every member of every open issue in its
initiative, ready or blocked. Two plans share each path that `meeting` returns
in either direction, on a repo that both name. Both directions count, because a directory on one side
meets several files on the other. Each shared path is written
`<repo>:<path>`. `services/plan_overlaps.py` is the one place that computes
shared paths, so every read naming an overlap names the same paths.
`GET /initiatives/shared-paths` answers each pair in a cut of the active plans
that shares a path. `slate initiatives shared-paths` prints that read, and
its `--json` is the route's answer, which a sibling tool reads. The plans tab
of `slate tui` draws it as a matrix.

`next` marks each row's overlaps, so the collision shows before anyone takes
the work:

| Row | `overlaps` reads held work | `ready_overlaps` reads free work |
| --- | --- | --- |
| an issue | each claimed plan, and each other claimed issue | nothing |
| a free issue | each claimed plan, and each other claimed issue | each other free ready row |
| an initiative | every open issue of its plan against each claimed plan and each claimed issue | nothing |

Each overlap is `{number, kind, title, holder, expires_ts, paths}`. `kind` is
`initiative` for a claimed plan and `issue` for one claimed issue. Each ready
overlap is `{number, title, paths}`. Free work sits in its own field because a
reader of `overlaps` defers each row it names as held.

Holding a claim warns `claimed_overlapping_paths` for each overlap with work
that another holder claims, on an issue and on an initiative alike. Nothing
refuses: two holders on the same code is often fine, and a refusal would make
both ask twice.

When a create, an edit or an idea's promotion names an issue's footprint, the
API warns `open_issues_sharing_paths` for each other open issue that shares a
path. Each warning names that issue and the shared paths. It counts blocked and
deferred issues, claimed or not. `next` names those only while someone holds
them. So whoever names the paths sees the other work without searching for each
path. The API warns of none where the write leaves the issue closed or names no
path.

A write normalizes each path, dropping `.` and empty segments, and refuses an
empty path, one climbing out with `..`, and a glob. Paths need a repo, because
a path is read in it.

- *Rejected:* globs. Whether two globs can match the same file is a harder
  question than whether one prefix holds another, and the author of an issue
  knows the directory it changes.

## Nothing closes an issue for its age

An issue stays open until someone completes or cancels it, however long it
sits. A stale-close bot closes real work that simply has not come up yet, and
the order already decides what gets done next. So age is never an input to
the order or to the status.

The age of an issue's last check decides when it is read again. A check closes
nothing itself, so an issue still closes only when someone completes or cancels
it. `checks.md` gives the intervals.

Closing is deliberate in both directions:

- **Completed** is refused while the issue has open children, because a parent
  is finished by its children.
- **Canceled** requires a `status_reason` or a `duplicate_of`, so a closed issue
  always says why.
- **Reopen** returns an issue to `open`, and clears when and by whom it closed,
  the reason and the duplicate link.

Completing or canceling an issue ends its claim and every worklog still open
on it, and the answer names each.

A close records `closed_by` beside `closed_ts`: the actor the client names,
else the token's username, else its subject. A token is the person's whichever session or worker
holds it, so only the client can say which one acted. The CLI names whoever
runs it, with the kind of actor as the prefix:

| `closed_by` | Who |
| --- | --- |
| `claude-code/<session>` | a Claude Code session that someone attends |
| `claude-code-unattended/<worker>/<session>` | a session that a named worker started |
| `claude-code-unattended/<session>` | a session that nobody attends, unnamed |
| `worker/<worker>` | a named worker running the CLI itself |
| `user@host` | a person at a terminal |

A scheduler names its worker in `SLATE_ACTOR`. Claude Code sets
`CLAUDE_CODE_SESSION_ATTENDED=0` in a session that nobody attends. Claims are
signed the same way. A null `closed_by` means unknown. A move
between completed and canceled keeps the first close's stamps. So `closed_by`
is accepted only on the change that closes an open issue, and any other PATCH
naming one answers 422.

A read narrows on the prefix: `slate issues list --status completed --closed-by
claude-code/` is what attended sessions finished, and `closed_by=` is the same
query parameter on `GET /issues`.

A completed parent never holds open children. A closed issue takes no new open
child, whether filed under it or moved there. Reopening a child returns each
completed ancestor to `open` in the same write, and the answer names each one.

## Labels are a closed vocabulary with exclusive groups

A label must exist before an issue can carry it, so a misspelling is refused
rather than becoming a second label. Labels sharing a `group_slug` exclude each
other, and an issue carries at most one label from each group.

`/labels` and `slate labels` manage the vocabulary. A label marks how an issue
was filed. A category that any kind carries is a tag, which
[records.md](records.md) covers.

## An initiative is a bounded outcome

An initiative groups issues toward something with a definition of done, and
lends them its score. Work with no end is a tag instead. An initiative
that can never finish would hold its issues together in the queue forever.
Only an active initiative lends its score and groups its issues, so
completing or dropping one leaves each issue still open inside it standing
alone.

**A summary says what is true when it is done.** It is one line of at most 240
characters, in words the name does not use, and quotes, dates and history stay in
the description. A create and a promotion require it, and an edit can change it
but never clear it. It is a field rather than the description's first paragraph,
so a program reads it and the schema holds its shape, where a parse would have to
guess which words were meant as the summary.

**An initiative reads which steps of its life it went through.** Every read of
one answers `steps`, each step a worklog of it checked, in position order, with that worklog's name, when it ended and the first session
in it. `stage` is the
furthest, or `idea` before any. `services/record_steps.py` derives both on every
read from the worklogs, so no stage is set by hand and none goes stale.
[worklogs.md](worklogs.md) says when a step is checked. `slate show` prints a
`steps:` line, and `slate initiatives list` and `slate tui` print the same marks
under each initiative with a step checked or not planned:

```text
  2804  ▰▱▱▱▱▱▱▱▱▱  1/10  Initiatives record the steps they went through  slate
        ✓shape 11-09  –design  ✓preflight 11-10  · build  · retro
```

**An initiative marks the steps it will not run.** `shape`, `design` and
`retro` can be marked, so `--not-planned <step>` on `slate initiatives create`,
`slate initiatives edit` and `slate ideas promote` names one of them, and the
flag's help lists them. It repeats, replaces the whole set, and
`--not-planned ""` plans every step again, as `--tag` and `--pursuit` do.
`preflight` and `build` are refused. Work large enough to be an initiative
needs a preflight, the check that one coordinator can run the plan and the stop
where the work plan is read before anything is dispatched. An initiative's
issues are its build. The database refuses a row for either too. These writes
refuse a field they do not name with a 422. An API without the field drops it
instead, so the CLI checks each answer marks the steps it sent. Each mark is a
row of `initiative_steps_not_planned`, and a step with no row is planned, so an
initiative that nobody marked plans every step. Every read answers
`not_planned_steps` in position order, and the steps line draws a dash before
each. A step checked before it was marked stays checked, and draws its check.
The choice is recorded before the work, so initiatives that skipped a step can
be compared with those that ran it.

## An initiative's progress counts each of its issues in one state

`GET /initiatives/progress` answers how far each initiative has come, and
`slate initiatives progress` prints it. It is the view Jira's epic progress bar
and Linear's project view give. Each issue counts in exactly one state, so the
counts add up to every issue in the initiative, closed ones included. An issue
takes the first state that holds:

| State | When |
| --- | --- |
| `completed`, `canceled` | its closing status |
| `running` | a live claim holds it |
| `waiting` | a live claim holds it, and its holder parked it with `slate claims wait` |
| `incoming` | it was filed and nobody has accepted it |
| `blocked` | an unclosed issue or its initiative's wait holds its start |
| `ready` | `next` would hand it out |
| `deferred` | its not-before day has not come |
| `awaiting_event` | it names an outside event in `waits_on_event`, and nothing above holds it |
| `shelved` | its initiative is someday, and nothing outside someday depends on it |
| `open_children` | only its open children hold it back |

A claim outranks every unclosed state. A held issue is being worked, whatever
else is true of it. Incoming outranks blocked, because nobody has accepted the
work its blockers hold back. No status says an issue is in progress. Its claim
says that.

One read answers any number of initiatives. Each `initiative` names one, in
the order named. With none named, the answer holds every active initiative in
the order to work them. Readiness is measured over the whole issue graph, so
one pass serves them all. The route's path is the name `progress`, so no
initiative may take that name.

For each initiative, the answer lists the issues running, waiting and blocked,
in queue order. Each carries what it depends on, so a held issue still shows
what holds it back. `next` is the
head of `GET /queue` for the initiative. It is read from the same readiness
pass, so the two never disagree. `closed` lists the closes inside the `since`
and `until` window, latest first. `totals` is what `GET /totals` answers for
the initiative over its whole life, whatever the window.

**`burnup` is the initiative's issues over its whole life**, the burn-up chart that
Jira draws for a release. Each step holds `scope`, the issues in the initiative
and not canceled, and `completed`, those of them completed, from its `ts` until
the next step. A step falls at each moment either changed, and a last one at the
read, so the last step is the counts above.

An issue joins an initiative when a write sets its initiative, and leaves when one
moves it elsewhere. The audit trail holds every such write, so membership is read
back from it rather than stored twice. One read of the trail's `issues` rows, and
one of the issues that have since left, serve every initiative the read answers,
however many it answers. An issue with no write that joined it was
in the initiative from its creation, as an issue imported without its history was.

Closes are read from each issue as it stands. A canceled issue leaves the scope at
its close. A completed one counts from its close, or from when it joined where that
came later. A close at no recorded time counts from when the issue joined, so the
last step still agrees with the counts. A reopened issue counts as it stands now,
and a deleted one is in no step.

- *Rejected:* an issue's creation as its join. An issue moved in later would read
  as scope the initiative held all along, which is the growth that the chart
  exists to show.

The window means what it means on every bounded read. A bound left out leaves
that end open, so the API given no `since` lists every close. "Recently" is the
CLI's choice. Given neither `--since` nor `--until`, it reads the closes since
the default that its help shows. `--since=` lists every close. The answer echoes
the window as `closed_since` and `closed_until`.

- *Rejected:* a recent default in the API. `since` would mean one thing on this
  route and another on every other.
- *Rejected:* a CLI composing the initiative, issue, queue and totals reads.
  That is four calls per initiative, and the states derive from readiness,
  which only the API derives.
- *Rejected:* `GET /initiatives/{id}/progress`. A name may hold a slash, and
  the path is decoded before routing, so the read of an initiative named
  `Ship/progress` would answer the progress of `Ship`. It also took one call,
  and one readiness pass, per initiative.

The bar spans the done and open issues and leaves out the canceled ones, as
the bar in `slate initiatives list` does. Done fills it in green. Its empty
cells are yellow for the work under way and red for the blocked, drawn by the
same `TallyBar` as `slate tui`'s bar. So without color it still reads as done
over done and open, with the blocked marked. `--json` prints
`{"items": […]}`, one entry per initiative, carrying every figure that the text
shows, with the initiative as its resource under `initiative`.

## The board read answers every initiative's counts, closes and issues, cheap enough to poll

`GET /initiatives/board` is what a live board polls. For each initiative at the
`status` asked for, active by default and in the order `GET /initiatives` lists
them, it answers the counts by state above, the repos, the pin, the live claim,
the tags and pursuits, the closes, the checked steps and stage, and a slim row per issue: the unclosed in queue order, then the
closed, latest first. Each initiative and each of its issues carries
`placed_score`, `effective_score`, `effective_band`, `score_inherited_from`,
`benefit_per_week`, `benefit_unit`, `cost`, `cost_basis` and `cost_unit`, as its
own read does. `totals` rolls the same counts and closes up over every
initiative, and `bands` per band of an effective score, fastest payback first.
Every band is in `bands`, whether or not an initiative is in it, and a pinned
initiative counts only in `pinned`.

**Each initiative's `by_repo` cuts its issues by the repo each names, and `repos`
rolls those cuts up per repo.** Both come most open first, with no repo last.
An initiative with no issues has one empty cut on no repo, so a board grouping by
repo draws every initiative somewhere. A repo's `initiative_count` is the
initiatives with a cut there. The cuts are counted by the same `counts_of` as the
bands, so a client grouping by repo draws numbers it is handed rather than
counting issues itself.

**`pursuits` and `tags` roll up the initiatives in each pursuit and carrying
each tag of their own.** An initiative in two counts in both, and those in none
make a last rollup whose `pursuit` or `tag` is null, where any exist. Every
active pursuit and every tag has a rollup, an empty one included, because a
pursuit that no work serves is the answer that the grouping exists to give. Each
comes with the fewest closes in 30 days first, then by name.

A rollup's `members` are the numbers of the initiatives that the board holds in
it, and its counts cover those. Every count in its `closes` also takes the
issues completed in the group's other initiatives, whatever their status. The
board holds one status, so an initiative completed last week is off it, and its
closes are still effort spent in its pursuit. Those closes are read once, back
as far as any count of closes reaches, so the read grows with recent closes and
not with the initiatives.

`untouched_longest` names the active initiative in the group touched longest ago.
Each initiative's `touched_ts` is the latest of when it was created, when it was
promoted from an idea, when a claim on it or one of its issues started, and when
one of its issues closed. A claim is kept after it ends, so a session that held
one and closed nothing still counts as a touch. A promoted initiative keeps its
idea's `created_ts`, so `records.promoted_ts` is the touch that says when it
became one.

Its queries do not grow with the initiatives: every read is one query over all
of them, and everything else folds those rows in memory. It builds no `issue_views` row, because that loads labels,
dependencies and comments that a board does not draw. A poll pays this many
times a minute, for as long as a board stays open, so a test pins the query
count.

**A close is a completed issue.** `closes` counts back from the moment of the read
over `last_24h`, `last_7d` and `last_30d`. `by_day` counts one entry per day of the
answer's `days`, the last 14 calendar days in the request's `timezone`. A canceled
issue never counts as a close, because the question is how much work finished. A
completed issue whose close has no recorded time counts in `states` and in no window.

**Long text is a second read.** `GET /initiatives/board/text` answers each
initiative's summary and whole description, and an excerpt of each of its issues.
Descriptions are most of what a list of initiatives weighs, so the poll never
carries them and a board reads text less often. An issue's excerpt is the first
paragraph holding prose, with headings, code, table rows and rules skipped and
inline markdown stripped, cut at a word near 300 characters. It is derived on
read, and walking a description is too cheap to be worth storing. An issue's whole
description stays on `GET /issues/{id}`.

The paths `board` and `board/text` are names that no initiative may take, as
`progress` is.

**`slate initiatives board` prints the board read, with each initiative's bar.** Its
`--json` adds `bar` to each initiative: `done`, `under_way`, `blocked` and `rest`, split
by the one rule that every bar that slate draws keeps. Under way is running and
waiting, and the rest is what open leaves after both. So a dashboard drawing an
initiative beside `slate tui` draws the numbers it is handed, and the split stays
slate's. Its text rows draw `progress`'s bar.

- *Rejected:* a dashboard reading `slate tui --json` for the counts. That is the tab's
  own state, shaped by what the screen draws, and it also reads the long text and the
  cursor's row.

- *Rejected:* polling `GET /initiatives/progress`. It answers whole issues with
  everything they join, and its `totals` walk each initiative's issue tree for
  worklogs and tokens, which a board draws for one row at most.
- *Rejected:* a `limit`. `totals` and `bands` need every initiative whatever the
  board shows, so a board cuts its scope in the client.

## The repo board read answers each repo's pace and how long its ready work has waited

`GET /repos/board` is what `slate tui`'s repos tab polls. A repo is a name on an
issue rather than a record, so the read groups every issue by that name. The issues
on no repo make a row of their own, with a null `repo`. Rows come by name.

Each row carries the initiative board's counts by state and its closes. Its
`closes_by_week` holds one count per week of the answer's `weeks`. Those are the
Mondays of the last `CLOSES_BY_WEEK` weeks in the request's `timezone`, the last the
week of the read. `ready` lists the repo's ready issues, the longest waiting first,
each with the `effective_band` of its score.
`totals` rolls the counts and closes up over every issue.

**A ready issue has waited since it was filed.** Readiness is derived on every read
and never stored, so no moment an issue became ready is recorded to count from.

Its queries do not grow with the repos, as the initiative board's do not. One
readiness pass, one read of the live claims and one read of every issue's slim
columns serve every row.

- *Rejected:* a route per repo. Nothing but an issue names a repo, so no record
  stands behind the path.
- *Rejected:* the wait's spans in the API. Each ready issue is in the answer, so
  a reader picks spans to fit its screen and names the oldest by title.

## How an issue lands is read once, from its description

Design ends each issue that it drafts on a `Lands:` line, such as
`Lands: main, with no pull request.` slate reads the last such line in
`services/issue_landing.py`. The line counts only at a line's start. Every
issue read serves the reading as `status.landing`, with its `kind` and its
`line`. The estimates weigh the same reading, and preflight's critical path
takes it from the read. So no client parses the line.

## Not built

- **Due dates.** An issue is ordered by its placed score and rank, never by a
  date it missed. `deferred_until_date` is the one date, and it only holds an
  issue back.
- **Sprints.** A sprint measures a team's throughput against a calendar. The
  queue here is taken one issue at a time in order. An estimate orders work
  through its score and is never a budget, as [weights.md](weights.md) says.
- **Custom workflow states.** The statuses are `incoming`, `open`, `completed`
  and `canceled`. Anything finer is a label.
