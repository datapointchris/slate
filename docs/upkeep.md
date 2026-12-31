# Upkeep passes

An upkeep pass reads the [change feed](change-feed.md) since the last
finished pass, and keeps slate's records true to what changed. slate computes
every finding that needs no judgment. An agent judges each one with slate's
ordinary verbs. This is a reconciler, in the shape of a Kubernetes controller:
each pass compares the records against what they should say, and writes the
difference.

`slate upkeep` is the CLI, and the API serves it under `/api/v1/upkeep`. A
runner drives one pass like this:

```bash
slate upkeep pending --json          # waiting: true when a pass has work and none is open
slate upkeep run --unscored 5 --json # opens the pass and prints its brief, with 5 more unscored slots
slate upkeep run --pathless 5 --pursuitless 5 --json   # 5 more issues naming no paths, and 5 ideas or free issues in no pursuit
SLATE_UPKEEP_PASS=12 slate issues edit 57 --path src/a.py    # the agent's writes, each stamped
SLATE_UPKEEP_PASS=12 slate issues edit 58 --benefit-per-week 2 --benefit-reason "Every sync starts clean"
SLATE_UPKEEP_PASS=12 slate ideas size 1860 --issues 1 --reason "One flag on the upload command"
slate upkeep leave 12 31 32 --note "the two plans change one file on purpose"
slate upkeep finish 12               # settles, places each moved slot, moves the cursor, prints the summary
slate upkeep undo 12                 # a person, later, where the pass got it wrong
```

| Verb | Who runs it |
| --- | --- |
| `pending` | the runner, on a timer |
| `run` | the runner |
| `leave <pass> <finding>...` | the agent, for each finding it judged needs nothing |
| `renew <pass>` | the agent, during a long read with no write |
| `finish <pass>` | the runner, once the agent exits |
| `undo <pass>` | a person |
| `show <pass>` | anyone |
| `list` | anyone |

`slate upkeep <verb> --help` lists each verb's flags. `run --json` prints the
brief alone, so its warnings go to stderr.

Constants in `services/upkeep_passes.py` set each limit of a pass:

- `LEASE`: how long a pass stays open with no stamped write
- `BRIEF_CHANGES`: the trail rows one pass covers
- `WAITING_RECORDS` and `LONGEST_WAIT`: when a pass has work
- `DUE_BATCH`: how many records due for a check one pass reads
- `SET_ASIDE_FOR`: how long a `due` finding that two passes left unsettled stays out
- `CLUSTER_SIZE` and `CLUSTER_SHARED_STEMS`: what makes a cluster of free issues

## A pass has work once 20 records wait, or once one has waited 12 hours

A waiting record is one that is due a check, one that a counted change reached
since the last finished pass, or an unscored slot that a claim let go.
`pending` answers them as `waiting_records`, and the longest wait as
`waiting_since`. `waiting` turns true at `WAITING_RECORDS` of them, or once one
has waited `LONGEST_WAIT`, while no pass is open under a live lease.

This is size-or-time batching, as a Kafka producer sends a batch once
`batch.size` fills or `linger.ms` passes. A runner starts one pass after
another while `waiting` stays true, so a backlog drains in batches of
`DUE_BATCH`. A large batch costs more per record, because each turn of the
agent's session reads its whole context again. A quiet tracker starts no agent.

A `due` finding that two passes briefed and neither settled is set aside for
`SET_ASIDE_FOR`. It leaves the count, the next briefs and the batch, so a
record that no pass can check does not keep a runner starting passes.

## `pending` counts only the changes a brief would read

`pending` counts the trail rows after the last finished pass's cursor that a
brief acts on:

- a write to a field that the brief reads: an issue's title, description,
  acceptance, status, initiative, parent or type; an initiative's
  name, summary, description or status; an idea's title or description
- any insert or delete of an issue, initiative or idea. Each insert also
  counts as a filing, in `filings`.
- any write to a dependency edge, an initiative's edge, a ref, or a footprint
  member, which holds an issue's repos and paths

`pending` never counts a write stamped with a pass. So no pass wakes the next
one. A worklog or a comment is never counted either.

A claim counts only when it stops holding an unscored slot, as `claims_ended`.
While the claim lives, slate refuses a pass's judgment of its record. No later
change need touch that slot again. So `claims_ended` counts an unscored slot
once its claim ends or expires after the last finished pass opened. When a
live claim holds the slot again, the count leaves it out. A claim on an issue
counts for the issue's slot, as a change to it does. Every other claim event
stays uncounted, because claims, worklogs and session reports are written all
day. Claims end on unscored slots rarely.

Four more counts leave `waiting` alone, because none needs an agent:

- **`unscored`** counts the open slots with no benefit judged in the unit in
  force. To judge them, a runner opens a pass when `unscored` is above 0, with
  `run --unscored <n>`.
- **`pathless`** counts the open issues naming no paths, and **`pursuitless`**
  the ideas and the issues in no initiative reaching no pursuit. Each leaves out
  a record that a finding of its kind named before, and one a live claim holds. A runner
  raises them with `run --pathless <n>` and `run --pursuitless <n>`.
- **`rescorings`** counts the benefits and the idea sizes that someone judged
  outside a pass. It adds each weights file that was applied. Each moves scores and changes
  nothing that a brief reads. A runner places those slots with `run`, then
  `finish`, and no agent between.

The CLI commits a JSON Schema of each `--json` answer:
`upkeep-pending.schema.json`, `upkeep-brief.schema.json` and
`upkeep-passes.schema.json`.

```json
{"waiting": true, "waiting_records": 24, "waiting_since": "2026-11-30T18:00:00Z",
 "changes": 14, "filings": 3, "due": 12, "claims_ended": 1, "unscored": 40,
 "pathless": 593, "pursuitless": 519, "rescorings": 1,
 "open_pass": null, "from_cursor": "1.48211.9071", "watermark_age_seconds": 0.0}
```

## One pass is open at a time, under a lease

A partial unique index on `upkeep_passes` admits one row in state `open`. A
second `run` answers 409 `upkeep_pass_open` and names the holder. `LEASE` must
outlast the longest stretch a runner's agent goes without a write, or its pass
lapses under it. Each stamped write moves the lease on, and `renew` moves it
on with no write, for a longer read. Kubernetes' `Lease` object works
the same way. It holds a leader only while the leader keeps renewing it.

Once the lease runs out, the pass is lapsed:

- every write under it, and `finish`, answers 409 `upkeep_pass_lapsed`
- the next `run` ends it `abandoned` and warns `upkeep_pass_abandoned`
- the next `finish` credits that pass with its stamped writes: its summary
  counts them, and its `undo` reverses them

Each pass covers up to `BRIEF_CHANGES` trail rows. `more_waiting` counts the rest. The
cursor moves only at `finish`. So a crash reads the same changes again, while
each finding is carried rather than raised twice.

## The agent's writes carry `Slate-Upkeep-Pass`, which `SLATE_UPKEEP_PASS` sets

While `SLATE_UPKEEP_PASS` holds a pass id, the CLI sends
`Slate-Upkeep-Pass: <id>` on every request. The API admits a write carrying it
only under three conditions:

1. the pass is open
2. its lease is live
3. the caller is the client that opened it

Admission renews the lease and stamps the write's trail row `upkeep/<id>`.
Each failed condition answers 409: `upkeep_pass_unknown`, `upkeep_pass_ended`,
`upkeep_pass_lapsed` or `upkeep_pass_not_yours`. A read ignores the header.
The `/upkeep` routes ignore it too. Each of them names its pass in the path.

The header is the only mark of a pass's write. When the agent sends a write
without it, the write is an ordinary one by its client. No hold refuses it,
no finding settles, and `undo` cannot reach it. The fold refuses a shaped
initiative to every service client, so that rule holds without the header.

## `assemble_brief` names what changed, what slate found, and what upkeep may not write

`assemble_brief` in `services/upkeep_passes.py` builds the brief. `run`
answers it, and `GET /upkeep/passes/{id}/brief` reads it again.

| Field | What it holds |
| --- | --- |
| `upkeep_pass` | the pass, with its cursors, lease and `restored` |
| `changes_read`, `changes` | the counted rows, grouped by the record each reaches, with its fields and writers |
| `owed` | each finding from an earlier pass still unsettled, first |
| `findings` | each finding this pass computed, grouped by `kind` in the order below |
| `finding_records`, `finding_records_missing` | each record an owed or new finding names, with its title, status, summary, description and an issue's initiative, read in one statement across the kinds, and each named number that holds no record |
| `pursuits` | each active pursuit's number, name and summary where `owed` or `findings` holds a `no_pursuit` finding, else empty |
| `held_by_person`, `held_by_claim` | what the holds below refuse |
| `unscored`, `cost_unit` | the slots that need a benefit judged in the unit in force, and that unit |
| `unsized` | the ideas that need a size judged from their description |
| `watermark_age_seconds`, `more_waiting` | the feed's lag, and the rows past this pass |

`unscored` lists every unscored slot that a change touched, a filing included,
as `listed_because: changed`. Each slot that `claims_ended` counts follows, as
`listed_because: claim_ended`. A pass lists such a slot once, because the next
pass reads only claims that ended after it opened. `run --unscored <n>` adds up
to n more, to the cap that `UpkeepRun.unscored` declares, as
`listed_because: asked`. They come head of today's order first. Each
slot's `judged` turns true once a benefit is written, so a brief read again
shows what is left. The agent judges each with `--benefit-per-week` and
`--benefit-reason` on the record's edit. [weights.md](weights.md) says what
the judgment scores.

`unsized` lists each idea whose description changed since its size was
judged, as `listed_because: description_changed`, then each idea never sized,
as `listed_because: unsized`. Each part is in today's order, up to
`IDEAS_SIZED_PER_PASS` in `services/upkeep_passes.py`, and an idea that
another holder's live claim holds stays out. The list reads each idea's state
rather than the pass's changes. So an idea that a pass left unsized heads the
next pass's list again, and a person's description edit lists it once that
edit is committed. A judgment keeps the SHA-256 of the description that it was
judged from, and `description_changed` means the two differ. The old size
keeps pricing the idea meanwhile. Each idea's `sized` turns true once a size
is judged from the description as it stands. The agent judges each with
`slate ideas size <idea> --issues <n> --reason "<why>"`, as how many issues
its work would take once planned, one per session's change.
[weights.md](weights.md) says what each size draws the estimate from.

Each finding carries an `id`, its `kind`, the `numbers` it is about, a
`summary`, and `detail`. `FINDING_KINDS` in `models/upkeep_pass.py` lists the
kinds. `openapi.json` publishes `kind` as an open string, because upkeep adds
kinds as it learns to find more. A reader keeps a kind it does not know. The
kinds:

- **`overlap`**: two open issues that share paths. One sits in a plan that a
  change touched. The other sits in another plan, or under another holder's
  claim. The finding names the two issues rather than their plans, so the
  edge that settles it holds one issue. Every other issue of either plan stays
  ready, because an overlap never shows that one initiative waits on another.
  Its `detail` holds `paths`, and `issues` with each side's `number`, `title`,
  `initiative`, `holder` and `held_through`. `holder` names the claim that
  holds the issue, its own or its initiative's, as the holds below read it.
  `held_through` is the record that the claim is on. An issue's own `Held`
  condition reads only its own claim, so it reads `False` under a claimed
  initiative, and `holder` is what says which side is held.
- **`duplicate`**: two open records that read alike
- **`missing_edge`**: an issue whose text names another open issue, as `#123`
  or `issue 123`, with no edge, parent or duplicate between them
- **`cluster`**: at least `CLUSTER_SIZE` free issues on one repo, each sharing
  a path and `CLUSTER_SHARED_STEMS` title stems with another, toward an
  initiative
- **`due`**: up to `DUE_BATCH` records due for a check, in the order they come
  due, so incoming filings are first
- **`missing_paths`**: an open issue naming no paths, so the overlap check
  above never reads it. Its `detail` holds `repo`, the checkout the agent
  reads to name them, or null where the issue names no repo either. The agent
  writes the repo first, then the paths.
- **`no_pursuit`**: an idea, or an issue in no initiative, reaching no
  pursuit, so the focus factor scores it −1 ([weights.md](weights.md)). Its
  `detail.kind` names the record's kind, which names the edit that places it:
  `slate ideas edit <n> --pursuit <pursuit>` for an idea, and `issues edit` for
  an issue. The agent places it in the one of the brief's `pursuits` that its
  work serves, or leaves it with a note where none fits. The list sits once in the brief rather than in each
  finding's `detail`, because every such finding chooses from the same rows.

Both raise one for each such issue that a change touched, a filing included,
as `listed_because: changed`. Both raise one for each such issue that the pass
reads as due a check, as `listed_because: due`. So the regular check cycle
fills each issue's missing parts as it reaches the issue, and no backfill is
needed. `run --pathless <n>` and `run --pursuitless <n>`
add up to n more, head of today's order first, as `listed_because: asked`.
Each counts its kind's owed findings against n, so a pass whose agent settled
none adds none to the next. A restored pass reads every open record as
touched, but raises these two only where a change reached the record, so a
restore raises no finding on every open issue. Neither raises one on a record
that another holder's live claim holds, because the pass may not write it.

## A finding stays owed until a stamped write or a `leave` settles it

Each finding has a `key` built from what it is about. So the next pass finds
the same key and carries the owed finding, rather than raising it again. A
finding settles in one of two ways:

- **`written`**: at `finish`, when a write stamped with the pass reached one of
  its records
- **`left`**: when the agent runs `leave`, with an optional `--note`

A stamped write to a benefit, a placement or an idea's size alone settles
nothing. It says
nothing about what the finding names.

`SETTLED_ONLY_BY` in `services/upkeep_passes.py` names two kinds that one kind
of write settles, and no other. A `missing_paths` finding settles only when a
stamped write leaves its issue naming paths. A `no_pursuit` finding settles
only when a stamped write places its record in a pursuit. A pass checks and
accepts the filings that it reads, and neither write names paths or a pursuit.
If either settled these findings, each would stay settled for good.

A `due` finding settles as `written` only once its record is checked, closed
or accepted, whoever wrote that. A path or a title edit leaves it owed, and
`leave` refuses it with `upkeep_due_finding_needs_a_check`. An agent that
cannot accept a filing records its verdict with `slate checks add`, and the
filing comes due again as `services/check_due.py` orders it.

Once a key settles, no later pass raises it again. A `due` key is the
exception, because computing it again says that its record is still due. This
is level-triggered reconciliation, as a Kubernetes controller acts on the state
it reads rather than on the event it once saw. When a pass fails or stops
short, its owed findings head the next brief. `upkeep_findings` stays out of
the audit trail, because each finding keeps its own settling.

## Two holds refuse a pass's write: a person's reversal, and another holder's live claim

As a stamped session commits, `services/upkeep_holds.py` reads each trail row
that the transaction wrote under the pass. The audit trigger writes those rows
for the ORM, Core statements and raw SQL alike, so no write path escapes the
check. `records_of_rows` in `services/record_changes.py` names the records
each row is part of, by the links that `slate show` reads. A refusal rolls the
whole transaction back.

- **`upkeep_held_by_person`**: a person wrote this field after a pass wrote
  it. From then on every pass is refused that field. An undo counts as a
  person's reversal, whatever session runs it. Until someone reverts a field,
  it stays open to passes. So a session's own filing holds nothing.
- **`upkeep_held_by_claim`**: another holder has a live claim on the record,
  or on the initiative whose plan holds it at `build`. A worker then never
  sees its issue canceled, moved, or its paths rewritten, mid-build. The
  claims are read when the pass admits the request, so a free filing placed
  into a claimed plan is not held. An edge holds only the record that waits.
  The session that holds the claim may still write.

Both answer 409 and name the field and the person's write, or the claim.

## `finish` settles and moves the cursor, and `undo` writes back what still holds

`finish` settles each finding that a stamped write reached, ends the pass
`finished`, and moves the cursor to the pass's end. Next it writes a first
estimate for each open record that has none, as [weights.md](weights.md) says.
Its summary's `estimated` line gives their count. It then places each slot
whose score moved past the weights' `replace_threshold`, under the pass's
stamp. Its summary lists each write as a line, such as `edited  57 acceptance`
`judged  58 2 per week: Every sync starts clean` or
`sized  1860 1 issue: One flag on the upload command`. The summary's `placed`
array lists each slot placed. A `placed` line gives their count. The summary
ends on `undo: slate upkeep undo 12`.

Once the finish commits, it fits the estimate's distance weights and `nearest`
where the newest fitted set is 7 days old, where none exists, or where the
weights changed since it. The fit runs in a transaction of its own, so a failed
fit leaves the finish committed and warns `estimate_fit_failed`. The summary
ends on an `estimate fit` line saying how the fit ended, such as
`set 4 in force, error 0.447 where set 3 scored 0.471, over 1,000 issues, converged`.
[weights.md](weights.md) describes the fit. The fit's write carries no pass
stamp, so `undo` leaves it alone.

`undo` is a person's verb, so no service scope reaches it. It walks the
pass's stamped rows newest first:

- **A field**: written back to its old value only where it still holds the
  pass's value. Otherwise the answer marks it `moved_since`, and the later
  write stays.
- **An edge or a ref**: one that the pass added is removed, and one that it
  removed returns.
- **A fold**: the initiative returns with its issues. `CARRIED_BY_FOLD` in
  `services/idea_folds.py` marks what the undo does with each table that the
  fold carried: it returns, it stays with the target, or it went with the
  fold. A returned part takes back the name it held before the fold. The
  answer names each kind, and each issue or part that moved again since.
- **A comment or a check's verdict**: no undo, marked `no_undo`.
- **A placement**: left alone, because the next `finish` places the slot
  again. A benefit is a field, so undo writes it back, with its reason and its
  unit.

Each write that the undo makes is stamped `upkeep-undo/<id>`, so the person
hold then covers it. Undo refuses an open pass, and one already undone. It
also refuses an abandoned pass that a later finish credited, and names that
pass, whose undo reverses both.

## An upkeep pass folds only an unshaped initiative

`slate initiatives fold <initiative> --into <initiative>` merges two plans for
one problem. The issues and documents move, and the folded number leads to
the other, as an idea's fold does. Each fold keeps an `initiative_folds` row,
so `undo` can put it back.

When a service client, or any caller under a pass, tries to fold an initiative
that holds a pitch or a design document, the API answers 409
`upkeep_fold_of_a_shaped_initiative`. Shaped initiatives merge rarely, so a
person decides those.

## Each upkeep write has its own scope, and `slate.records.read` reads them

- **`slate.upkeep.run`**: `run`, `renew`, `leave` and `finish`
- **`slate.initiatives.fold`**: `slate initiatives fold`
- **`slate.records.judge`**: each benefit and each idea's size judged
- **`slate.records.plan`**: placing an issue or an idea in a pursuit
- **`slate.records.read`**: `pending`, `list`, `show` and the brief, as it
  reaches every read

Every other write under a pass needs the scope that reaches its route.
