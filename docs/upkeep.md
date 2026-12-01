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
slate upkeep run --json              # opens the pass and prints its brief
SLATE_UPKEEP_PASS=12 slate issues edit 57 --paths src/a.py   # the agent's writes, each stamped
slate upkeep leave 12 31 32 --note "the two plans change one file on purpose"
slate upkeep finish 12               # settles what was written, moves the cursor, prints the summary
slate upkeep undo 12                 # a person, later, where the pass got it wrong
```

| Verb | Flags | Who runs it |
| --- | --- | --- |
| `pending` | `--json` | the runner, on a timer |
| `run` | `--json` | the runner |
| `leave <pass> <finding>...` | `--note`, `--json` | the agent, for each finding it judged needs nothing |
| `renew <pass>` | `--json` | the agent, during a long read with no write |
| `finish <pass>` | `--json` | the runner, once the agent exits |
| `undo <pass>` | `--json` | a person |
| `show <pass>` | `--json`, `--brief` | anyone |
| `list` | `-n`, `--json` | anyone |

`run --json` prints the brief alone, so its warnings go to stderr.

## `pending` counts only what a brief would read, so a quiet tracker starts no agent

`pending` counts the trail rows after the last finished pass's cursor that a
brief acts on:

- a write to a field that the brief reads: an issue's title, description,
  acceptance, paths, repo, status, initiative, parent or type; an initiative's
  name, summary, description or status; an idea's title or description
- any insert or delete of an issue, initiative or idea, counted again as
  `filings`
- any write to a dependency edge, an initiative's edge, or a ref

`pending` never counts a write stamped with a pass. So no pass wakes the next
one. A claim, a worklog or a comment is never counted either. Records due for
a check count once every 6 hours, as `due`.

`waiting` is true when something counted and no pass is open under a live
lease. The CLI commits a JSON Schema of each `--json` answer:
`upkeep-pending.schema.json`, `upkeep-brief.schema.json` and
`upkeep-passes.schema.json`.

```json
{"waiting": true, "changes": 14, "filings": 3, "due": 2,
 "due_read_ts": "2026-11-30T18:00:00Z", "due_every_hours": 6,
 "open_pass": null, "from_cursor": "1.48211.9071", "watermark_age_seconds": 0.0}
```

## One pass is open at a time, under a 90-minute lease

A partial unique index on `upkeep_passes` admits one row in state `open`. A
second `run` answers 409 `upkeep_pass_open` and names the holder. The lease
is longer than a runner's 60-minute agent timeout. Each stamped write moves
it on, and `renew` moves it on with no write. Kubernetes' `Lease` object works
the same way. It holds a leader only while the leader keeps renewing it.

Once the lease runs out, the pass is lapsed:

- every write under it, and `finish`, answers 409 `upkeep_pass_lapsed`
- the next `run` ends it `abandoned` and warns `upkeep_pass_abandoned`
- the next `finish` counts its stamped writes as that pass's own

Each pass covers up to 2000 trail rows. `more_waiting` counts the rest. The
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

## `assemble_brief` names what changed, what slate found, and what upkeep may not write

`assemble_brief` in `services/upkeep_passes.py` builds the brief. `run`
answers it, and `GET /upkeep/passes/{id}/brief` reads it again.

| Field | What it holds |
| --- | --- |
| `upkeep_pass` | the pass, with its cursors, lease and `restored` |
| `changes_read`, `changes` | the counted rows, grouped by the record each reaches, with its fields and writers |
| `owed` | each finding from an earlier pass still unsettled, first |
| `overlaps` | each plan that a change touched, where it shares paths with another plan or with an issue that another holder claims |
| `duplicates` | two open records that read alike |
| `missing_edges` | an issue whose text names another open issue, as `#123` or `issue 123`, with no edge, parent or duplicate between them |
| `clusters` | three or more free issues on one repo that share a path and two title stems, toward an initiative |
| `due` | every incoming filing, and every 6 hours up to 20 other records due for a check |
| `held_by_person`, `held_by_claim` | what the holds below refuse |
| `watermark_age_seconds`, `more_waiting` | the feed's lag, and the rows past this pass |

Each finding carries an `id`, its `kind`, the `numbers` it is about, a
`summary`, and `detail`. An overlap's `detail` holds `kind`, `paths`, and
either both plans' titles or the issue's `holder`.

## A finding stays owed until a stamped write or a `leave` settles it

Each finding has a `key` built from what it is about. So the next pass finds
the same key and carries the owed finding, rather than raising it again. A
finding settles in one of two ways:

- **`written`**: at `finish`, when a write stamped with the pass reached one of
  its records
- **`left`**: when the agent runs `leave`, with an optional `--note`

Once a key settles, no later pass raises it again. When a pass fails or stops
short, its owed findings head the next brief. `upkeep_findings` stays out of
the audit trail, because each finding keeps its own settling.

## Two holds refuse a pass's write: a person's reversal, and another holder's live claim

Before each flush of a stamped session, `services/upkeep_holds.py` checks
every row it would write.

- **`upkeep_held_by_person`**: a person wrote this field after a pass wrote
  it. From then on every pass is refused that field. An undo counts as a
  person's reversal, whatever session runs it. Until someone reverts a field,
  it stays open to passes. So a session's own filing holds nothing.
- **`upkeep_held_by_claim`**: another holder has a live claim on the record,
  or on the initiative whose plan holds it. A worker then never sees its issue
  canceled, or its paths rewritten, mid-build. The session that holds the
  claim may still write.

Both answer 409 and name the field and the person's write, or the claim.

## `finish` settles and moves the cursor, and `undo` writes back what still holds

`finish` settles each finding that a stamped write reached, ends the pass
`finished`, and moves the cursor to the pass's end. Its summary lists each
write as a line, such as `edited  57 acceptance`, and ends on
`undo: slate upkeep undo 12`.

`undo` is a person's verb, so no service scope reaches it. It walks the
pass's stamped rows newest first:

- **A field**: written back to its old value only where it still holds the
  pass's value. Otherwise the answer marks it `moved_since`, and the later
  write stays.
- **An edge or a ref**: one that the pass added is removed, and one that it
  removed returns.
- **A fold**: the initiative returns with its issues and documents.
- **A comment or a check's verdict**: no undo, marked `no_undo`.

Each write that the undo makes is stamped `upkeep-undo/<id>`, so the person
hold then covers it. Undo refuses an open pass, and one already undone.

## An upkeep pass folds only an unshaped initiative

`slate initiatives fold <initiative> --into <initiative>` merges two plans for
one problem. The issues and documents move, and the folded number leads to
the other, as an idea's fold does. Each fold keeps an `initiative_folds` row,
so `undo` can put it back.

When a pass tries to fold an initiative that holds a pitch or a design
document, the API answers 409 `upkeep_fold_of_a_shaped_initiative`. Shaped
initiatives merge rarely, so a person decides those.

## Two scopes reach upkeep

- **`slate.upkeep.run`**: `pending`, `run`, `list`, `show`, the brief, `renew`,
  `leave` and `finish`
- **`slate.initiatives.fold`**: `slate initiatives fold`

Every other write under a pass needs the scope that reaches its route.
