# Records

slate's planning records are ideas, initiatives, issues and pursuits. An
idea is work that may happen. An initiative is a committed outcome that groups
and orders issues. An issue is one change with its acceptance. A pursuit is a
finite condition that one stretch of work brings about, toward one of the fleet
vision's big ideas, read from what is measured. Ideas, initiatives and issues in
no initiative join it, and its roadmap orders them in phases.

## Every kind is one record, numbered from one sequence

`records` holds one row per number, saying which kind holds it. The number
comes from the Postgres sequence `record_numbers`. Each kind's table,
`ideas`, `initiatives`, `issues` and `pursuits`, references its row one to
one.

That is class table inheritance: a supertype table with what every kind
shares, and a table per kind with what is its own. Anything that attaches to
"a record" holds one foreign key to `records`, whatever the kind. A claim, a
worklog, a document and a comment each do.

Each kind's table carries its kind beside the number, and the reference is on
the pair. So the database refuses an issue whose number `records` holds as an
initiative's.

- *Rejected:* an exclusive arc, where each attaching table holds one nullable
  foreign key per kind and a `CHECK` that exactly one is set. Every attaching
  table grows a column for every new kind, and resolving a bare number means
  trying each table in turn.
- *Rejected:* one table for every kind. An issue's rank, type, dependencies
  and deferral mean nothing on an idea, so most columns would be null on most
  rows, with a `CHECK` per kind to say which.

Each kind keeps its own UUID `id` as its key, which its own edges use: an
issue's parent, its dependencies, its labels. The number is the handle a
person or an agent types.

`records` also holds `rank`, the place that each record takes in the queue, so
ideas, initiatives and issues are ordered in one space. A pursuit holds no
work, so it never takes a place. [issues.md](issues.md) gives the order.

## A number reads as its kind's whole record

`GET /records/{number}` answers `{kind, number, record}`, where `record` is
the read the kind's own route gives, with every claim the record has had:

| `kind` | `record` is what this answers |
| --- | --- |
| `idea` | `GET /ideas/{number}` |
| `initiative` | `GET /initiatives/{number}` |
| `issue` | `GET /issues/{number}` |
| `pursuit` | `GET /pursuits/{number}` |

`kind` discriminates the union in the OpenAPI schema, so a typed client
decodes `record` into the right shape before reading it. A number that nobody
holds answers 404. A number read through another kind's route answers 404
naming the kind that holds it: `issue 1501 not found: #1501 is an initiative`.
`slate show <number>` prints any record through its kind's own renderer, and
adds a `conditions:` line read from the record's resource. Its `--json` prints
the record's resource, as `§ Under the resource media type, every record
answers as a resource` gives it, and each kind's own show prints the same.
`slate show 1501 412` prints each record in turn, whatever their kinds, so one
call reads an initiative and an issue, through the batch read the next section
gives.
`slate show <number>.<seq>` prints a worklog with its `conditions:` line, and
its `--json` is the worklog's resource, named `slate/worklogs/<number>.<seq>`. A worklog is not a record, so
`slate search --kind` does not take `worklog`.

## Several numbers read in one request, and each record answers as its read of one

`GET /records/batch?number=4943&number=6524&number=4086` answers
`{items, missing, failed}`:

- **`items` holds each record that answered, in the order asked**, as its read
  of one answers it: `{kind, number, record, score, estimate, asked_as}` under
  plain JSON, and its resource under the resource media type. `fields` cuts
  each item as it cuts one record's read, and `Slate-Fields` names the paths.
  A number is `N` or `#N`, and a number asked twice answers once.
- **A retired number answers the record it leads to, with or without
  `Slate-Follow-Redirects`.** `asked_as` names the number asked for: at the top
  of a default item, and at `status.asked_as` in a resource. It is null where
  the number asked for is the record's own. A read of one that followed a
  redirect carries it too, at `/records/{number}` and at each kind's own route
  under the resource media type. A cut keeps a set `status.asked_as` whatever its
  `fields`, because without it a reader cannot tell which number led to the
  record. The header guards a client from before folds, which writes by the
  `id` its read answered. Only a client that reads `asked_as` sends the batch.
- **`missing` lists each number that holds no record and leads to none.**
- **`failed` lists `{number, error}` for each record that failed to compose**,
  and the others still answer. `error` is what its read of one answers with
  500, such as `Internal server error: RuntimeError`, and the API logs the
  traceback as `record_batch_item_failed`. A database error fails the whole
  request, as it fails a read of one. Postgres aborts the transaction on the
  first, so every item after it would fail for the same reason.
- **One request reads at most 100 numbers**, and `openapi.json` publishes the
  bound as the parameter's `maxItems`. A 101st answers 422 with `code`
  `too_many_records`, and a number that is not one answers 422 with `code`
  `not_a_record_number`. The items compose in turn on the request's one
  connection, so the bound caps how long one request holds it. On the
  scale-600 seed of 2026-12-29, 100 initiatives composed in 4.2-8.4 s as
  resources and 0.7-1.2 s as default reads, inside the CLI's 30 s request
  timeout.
- **The batch derives once for all its items**: one score derivation, one
  readiness measure, each part as one query over every number, and each kind's
  rows as one query. Its statements grow with the kinds among the items more
  than with their count.
- **It answers untagged**, as `conditional-reads.md` gives. Each item composes
  under a child span named `compose batch record`, which names its record as
  `slate.record.number`, as `tracing.md` gives. Its `record_batch_read` log
  line names the numbers asked, the redirects it followed, and the missing and
  failed ones.

Five records read on the replay's scale-600 seed of 2026-12-29, as five reads
of one and as one batch read. Each time is the median of five, with statement
logging off. Each statement count is Postgres's `log_statement = 'all'` lines
for the read, once its scores were memoized:

| Records | Answer | Reads of one: statements, ms, bytes | Batch: statements, ms, bytes |
| --- | --- | --- | --- |
| initiative 6990, its issues 6987 and 6989, issues 4367 and 4368 | default | 203, 1,902, 9,182 | 56, 481, 9,223 |
| the same | resource | 224, 2,353, 14,695 | 79, 588, 14,736 |
| the same | `fields=header` | 157, 1,880, 2,747 | 45, 549, 2,788 |
| issues 4367, 4368, 4369, 4370 and 4384 | default | 227, 2,295, 9,878 | 49, 352, 9,919 |
| the same | resource | 218, 2,238, 11,421 | 54, 403, 11,462 |
| the same | `fields=header` | 177, 2,375, 2,724 | 38, 482, 2,765 |

The seed holds about 9,600 unclosed issues, against production's 1,250, so its
times run long. The statement counts carry over.

`slate show <n> <n>...` sends the batch read for two or more numbers, 100 to a
request, and prints each record as its read of one prints it. Text sends two:
the records, and the same numbers cut to `status.conditions` for each
`conditions:` line. A number that holds no record prints
`error: record <n> not found` to stderr in its place, and one that failed
prints `error: record <n> failed to read: <error>`. The rest still print, and
the command exits 1. Each line carries no recovery hints, which a read of one
adds. Against an API older than the batch read, the route answers 404, or 422
with no `code` because that API reads `batch` as a record number. A
`slatefake` that leaves the route out answers 501. The CLI then reads each
number alone and prints the same. Each 422 of the batch's own carries its
`code`, so the CLI prints it rather than reading each number alone.

## A retired number answers the record it leads to for a client that asks, and refuses a write

A fold retires an idea's number into `record_redirects`, with the number it
leads to, `reason` `folded`, and the idea's `id`, title, priority, flow and
`created_ts`. `ideas.md` describes the fold.

- **A read follows the redirect only under `Slate-Follow-Redirects: true`.**
  With it, `GET /records/4086` answers the redirect's target under that
  record's own number. A kind's route does the same where the target is that
  kind, by number or by the idea's old `id`.
- **A read without the header answers 404 naming the redirect:**
  `record 4086 not found: #4086 was folded into initiative #2356 on
  2026-11-24`. A CLI released before folds reads a record, then deletes or
  transitions it by the `id` that read answered. Following for it would act
  on #2356 when #4086 was typed, so the answer changes shape only for a client
  that asks.
- **A kind's route of another kind answers that 404 with or without the
  header:** `idea 4086 not found: #4086 was folded into initiative #2356 on
  2026-11-24`.
- **A write answers 409 naming the record to write to:** `#4086 was folded into
  initiative #2356 on 2026-11-24; run it against #2356`. A write through an old
  number is never sent on, because its sender chose that record and may not
  mean the other. The date reads in the request's `timezone`. A write to the
  idea that waited on its row while the fold ran gets the same 409.
- **Every record's read lists the numbers that lead to it** in
  `redirected_from`, as `[{number, reason, former_kind, former_title,
  redirected_ts, sentence}]`, oldest first. `sentence` is the line the 404 and
  the 409 carry. A wrong fold shows there.
- **A document read through the old number answers the one the fold moved**,
  wherever later folds moved it. `document_redirects` keeps each moved
  document's old number and name, mapped to the document's `id`. Where the old
  number held no document of that name, the read answers the target's own.
- **A search for the old number lists the record it leads to.**
- **The record's changes include the folded idea's own rows**, under its old
  `id`.
- **A worklog's old name answers the worklog, reads and writes alike.**
  `GET /worklogs/4086.1` answers `2356.6`. The name is a second name for the
  same worklog, so no caller reaches another one through it.

A number that nobody ever held still answers `record <n> not found`.

The CLI sends the header on every request. `slate show 4086` opens on
`#4086 was folded into initiative #2356 on 2026-11-24.` before the record,
which lists `Numbers leading here`. `slate show 4086.1` opens on
`Worklog 4086.1 is now 2356.6.`. A CLI write through the old number prints the
API's 409 as its `error:` line and exits 1. The CLI sends each write by the
number typed rather than by the `id` a read answered first, because that read
may have followed the redirect to another record.

## A record's changes are every write to it and to the rows hanging off it

`GET /records/{number}/changes` answers the record's rows of `audit_trail`,
newest first. Each says when it was written, by which actor, to which table
and key, and the columns it changed with their old and new values.
`is_own_row` marks a write to the record's own row, in its kind's table or in
`records`. `limit` keeps the latest.

`GET /changes` serves the same rows across every record, in commit order,
as [change-feed.md](change-feed.md) describes. Each row names `session_id`,
the agent session that wrote it. A person's own write has none.

`slate show` and each kind's own show print no changes unless `--changes
<count>` is given. Each change line then names its actor and its writer's session,
or says `by hand` where a person wrote it. Most reads want only the record.
A failed read leaves the record printed
and names the failure on stderr. A `--changes` the caller set makes the failure
the command's, because the changes are then what it asked for. `--json` reads
no changes unless `--changes` is set. An insert holds the whole row, so a
record's changes repeat each comment and each document version in full. With
`--changes <count>`, the resource carries the latest `count` as
`status.changes`.

A row hangs off a record when single-column `ON DELETE CASCADE` foreign keys
lead to it from the record, through any number of rows: a claim on the
record's number, then a wait on that claim. Deleting the record deletes the
row, so the row is part of it. The read takes that list from the schema's
foreign keys, so a table added later is read with no change to the read.
These cases are set by hand in `services/record_changes.py`:

- A worklog's spans are left out. Each is a session joining or leaving the
  worklog, and every hold and resume writes several.
- A record reads every kind row that held its `id`. A promotion keeps the
  idea's `id` on the new kind's row, so the idea's writes stay in the number's
  history.
- An issue's comments in `issue_comments`, a table imported rows name and no
  model maps, are read by the issue each one names.
- A record's artifacts, whose key onto the record refuses its delete rather
  than cascading, as `artifacts.md` says. Their versions hang off them by
  cascade as usual.

A row naming another by a key that a person never sees, as a tagging names its
tag by `tag_id`, reads that row's name beside the key in `referenced_names`. The
named table marks the column that identifies it to a person in its `info` under
`KNOWN_BY`: a tag's `name`, a label's `slug`. The read finds every column
keying a marked table from the schema's foreign keys. A row since deleted reads
the name its own delete held.

An issue moving into an initiative is that issue's change, not the
initiative's. Its key onto the initiative sets null on delete, so the
initiative's deletion leaves the issue standing.

The trigger stores only the columns that an update changed, so the update ending
a claim names no record. An insert or a delete holds the whole row, so it names
the row's parent. The read finds each row hanging off the record by the parent
its insert or delete names, then every write to that row by its key. A GIN
index over the `changes` of every insert and delete serves each parent column
through one containment test, `changes @> {"record_number": {"new": 412}}`. So
a table added later needs no index of its own.

Audit rows imported with another tracker's rows keep the table names, keys and
actors they were written with. An issue's own rows match on its UUID, which the
import keeps. Comments on that schema lived in `issue_comments`, keyed by their
own id there. A tracker whose audit trail started after its rows did holds
deletes with no insert before them. The read matches a delete's old parent for
that reason.

- *Rejected:* the changes inside each kind's read. An issue's writes answer
  that read, so every write would read its whole audit trail back.
- *Rejected:* a hand-written list of the tables hanging off each kind. Nothing
  kept it level with the schema.

## A search reads every kind and every status, and a number names its record

`GET /records?search=<words>` lists each record whose text holds every word,
in any order. The text is the title and description, an issue's acceptance,
and an initiative's or a pursuit's summary. A double-quoted run in the search
matches only as one phrase, with its runs of spaces read as one space. So
`"device login"` finds the records that hold those words side by side, as a
rename sweep needs. GitHub's and Google's search read quotes the same way. A
quote that nothing closes answers 422. From a shell the phrase is typed inside
single quotes, as `slate search '"device login"'`, because the shell strips the
outer ones. A word that is a number, as `2175` or `#2175`,
also matches the record with that number. That record lists first, ahead of the
records whose text cites it, because a reader typing a number is looking for
that record. It reads every status, because the record a reader remembers may
be the one that closed. Unclosed records come next, then the highest placed
score, then the newest. Each row carries its `placed_score`, null where no
upkeep pass placed it. An idea has no status, so it sorts with the unclosed. A
pursuit has no score, so it sorts with the unscored among its peers. `kind`
narrows the list to one kind. `slate search <words>` prints it. `slate issues
list --search <words>` asks `GET /issues?search=` instead, beside every issue
filter, and matches a number and a phrase the same way. A number that a fold retired
matches the record it leads to.

## Tags are a short closed list ideas, initiatives and issues carry, and an issue reads its initiative's

A tag is a category with no end, such as `security`. A tag exists before a
record carries it, created with a one-line description. A write naming a tag
nobody made is refused with 422, naming every tag and the ones near what was
typed:

```text
Unknown tag 'perf'. A record carries only a tag that exists: performance, security. Near what was typed: performance. `slate tags create` adds a tag.
```

So `perf` beside `performance` cannot become a second tag that splits the
records that a filter finds.

`tags` holds the list, keyed by an integer `id` with a unique `name`.
`record_tags` holds one row per record and tag, keyed on `(record_number,
tag_id)`, with an `ON DELETE CASCADE` key onto `records.number` and another
onto `tags.id`. It hangs off `records` as claims and documents do, so one
table serves ideas, initiatives and issues, deleting a record deletes its
rows, and `slate show` prints each tagging among the record's changes, under
the tag's name. A rename writes the tag's row alone, because a membership names
the tag by its id.

An issue reads as carrying its own tags plus its initiative's, derived on every
read as its readiness is. Its read holds both: `tags` is its own,
which its writes set, and `effective_tags` is the union, which a `tag` filter
matches. So tagging an initiative reaches every issue in it, and moving an
issue between initiatives changes what it reads with nothing stored on the
issue. A finished initiative still lends its tags, because a category stays
true of finished work.

`tag` narrows each kind's list and every read `ReadyFilter` filters, such as
`GET /queue` and `POST /claims/next`. An API from before tags drops `tag` and
`tags` and answers 200, so the CLI checks every answer to a `--tag` it sent. A
list row or a written record not carrying the tag fails the command. A hold
whose issue lacks it is released.
`tags` on a create sets the record's own, and `tags` on an update replaces the
whole set. A promotion keeps the idea's tags on the number unless the request
names its own. `GET /tags` lists each tag with how many open records of each
kind carry it themselves, and `GET /vocabulary` carries the same list.
Deleting a tag takes it off every record, closed ones included, and the answer
names each with `tag_removed`.

Labels stay apart. They mark how an issue was filed, they reach only issues,
and their groups exclude each other.

- *Rejected:* free-text tags. Nothing stops `perf`, `performance` and `speed`
  from meaning one thing, and a filter on any of them misses the rest.
- *Rejected:* a membership keyed on the tag's name. A rename would rewrite
  every row carrying it, and change the key under which each row's history is
  read.
- *Rejected:* copying an initiative's tags onto its issues. The copy goes stale
  the moment the initiative's tags change or the issue moves.

## Refs name what a record came from, and each list narrows to the records naming a prefix

A ref is a key that the system holding something gave it, such as an inbox
row's `capture/<id>`, or an http or https URL. Ideas, initiatives and issues
each carry refs. slate stores a ref as given. It never resolves a key or
fetches a URL, so a source can move or vanish without slate knowing, and no
source needs slate to understand it. The read derives `kind` from the ref:
`url` for an http or https URL with a host, `key` for anything else.

The link is written once, on the record that makes the reference. The system
that the ref names reads it from the other side, by prefix. That is the stored
half of a backlink, as GitHub's cross-reference timeline event is. `ref` is
one of the groupings that narrow every kind, beside `tag` and `pursuit`, so
`GET /issues`, `GET /initiatives`, `GET /ideas` and `GET /queue` each keep the
records carrying a ref that starts with it. Each list's status default still
applies, so `GET /issues?status=all&ref=capture/` reads every issue filed from
an inbox capture.

`record_refs` holds one row per record and ref, keyed on `(record_number,
ref)`, with an `ON DELETE CASCADE` key onto `records.number`. Each row keeps a
`note`, the `linked_by` who linked it, and `linked_ts`. It hangs off `records`
as tags do, so `slate show` prints each link among the record's changes. A
`text_pattern_ops` index on `ref` serves the prefix read under any collation.

- `refs` on `POST /issues`, `POST /initiatives` and `POST /ideas` links each
  ref as the caller, so a filing and its link are one write.
- `POST /issues/{id}/refs`, `POST /initiatives/{id}/refs` and
  `POST /ideas/{id}/refs` link more, with one `note` and `linked_by` for all.
  `linked_by` left out signs each with the caller. A ref that the record
  already carries keeps its note and linker, and the answer warns
  `ref_already_linked`. A service reaches these through `slate.refs.write`,
  and a `linked_by` naming anyone but its client id is refused.
- A promotion keeps every ref where it is, because each row keys on the
  number that the promotion keeps.
- Every read of the three kinds carries `refs`, oldest first.

The CLI checks every answer to a `--ref` it sent, as it does for `--tag`. An
API from before refs drops the filter and the field and answers 200. A list
row carrying no ref with the prefix fails the command, and so does a created
record missing a ref that it was sent. Without the check, a caller asking
whether any record already names its key would read every record as naming it.

- *Rejected:* a refs table per kind. The three kinds share one number
  sequence, so one key on the number serves them all. One prefix index and one
  link path then serve every kind, and a promotion moves no row.
- *Rejected:* finding keys in descriptions. A key written in prose is easily
  shortened, and a shortened key matches nothing.

## A pursuit is a measured condition ideas and initiatives join, and an issue reads its initiative's

A pursuit is a finite condition that one stretch of work brings about, toward
one of the fleet vision's big ideas, read from what is measured rather than from
time spent. It completes once its measure holds, or it is dropped, and a new
pursuit then takes the next step toward the same idea. Linear draws the same layer, where an Initiative groups Projects toward
a company objective. An OKR pairs an objective with the key results that measure
it, as a pursuit pairs its summary with its measure, and differs by being
time-boxed.

`pursuits` is a fourth kind's table, so a pursuit takes its number from the
same sequence, and `slate show`, `slate search`, comments and documents reach
it. It holds a `name`, a one-line `summary` of what the condition means, a
`description`, a `measure`, a `serves`, and a `status` from `pursuit_statuses`, which
`slate vocabulary` prints. A drop needs a `status_reason`, and completing or
dropping one stamps `closed_ts`. An active pursuit's name is its own, through a
partial unique index. A name shaped like a number is refused, because
`--pursuit` takes either.

`measure` is one line naming the command that reads where the pursuit stands,
and null where nothing measures it yet. `--measure` sets it on `slate pursuits
create` and `edit`, and an empty value clears it. `slate pursuits list` prints
it under `MEASURE`, `-` where it is null, and `slate pursuits show` prints it
on a `measure:` line, naming `slate pursuits edit <n> --measure <command>`
where it is null.

`serves` is the key of the big idea the pursuit serves, from the fleet vision's
table, such as `workstations-and-homelab`, and null where it names none yet.
slate refuses a value that is not lowercase words joined by hyphens, and checks
no key against the vision, whose table it never reads. `--serves` sets it on
`slate pursuits create` and
`edit`, and an empty value clears it. `slate pursuits list` prints it under
`SERVES`, and `slate pursuits show` on a `serves:` line.

`record_pursuits` holds one row per member and pursuit, keyed on
`(record_number, pursuit_id)`. Each half is an `ON DELETE CASCADE` key, one
onto `records.number` and one onto `pursuits.id`. An idea, an initiative or an
issue in no initiative joins. The membership hangs off both records, so `slate
show` prints a placing among the member's changes and the pursuit's, under the
pursuit's name.

An issue in an initiative reads its initiative's pursuits, derived on every
read as its inherited tags are. It holds none of its own, so its read holds one
list. A write setting `pursuits` on such an issue is refused with 422. An
issue joining an initiative drops its own, warning `pursuits_dropped` for each,
as a promotion or fold of an idea into such an issue does. A free issue's own
rows are its pursuits, so the focus factor, a pursuit's members and `--pursuit`
filters read them as an initiative's.

Every idea, initiative and issue read, and each initiative on `GET
/initiatives/board`, carries `pursuits` as `[{number, name}]`, in number order.
`pursuits` on an idea, initiative or free issue create sets them, and on an
update replaces the set. It takes numbers. A number naming no pursuit is refused
with 422, naming every active one:

```text
#9999 names no pursuit. The active pursuits: #2950 Data Warehouse. `slate pursuits create` adds a pursuit.
```

A completed or dropped pursuit takes no new members. A write placing a record
in one answers 409:

```text
Pursuit 'Mobile App' is dropped. Reopen it before placing work in it.
```

A record already in it stays, so an edit to that record still goes through. A
promotion naming pursuits meets the same refusal.

`--pursuit` takes a number or the exact name. The CLI reads a name's number
with `GET /pursuits/{ref}` before the write, which is why `slate.records.plan`
reaches that read. A promotion to an initiative, or to an issue in none, keeps
the idea's pursuits unless the request names its own. A promotion to an issue in
an initiative drops them, with a `pursuits_dropped` warning naming each, because
that issue takes its initiative's.

`pursuit` narrows `GET /ideas`, `GET /initiatives`, `GET /issues` through each
issue's initiative, and every read `ReadyFilter` filters, such as `GET /queue`
and `POST /claims/next`. A filter naming no pursuit answers the same 422,
with the names near what was typed. The CLI checks every answer to a
`--pursuit` it sent, as it does `--tag`, because an API from before pursuits
drops the filter and answers 200.

A tag and a pursuit are the two groupings, the filters that narrow ideas,
initiatives and issues alike.
`RecordGroupings` declares them and `narrowed_to_groupings` applies them, at each
list and at the queue. A queue filter declared outside it reads only issues, so
a filter added there leaves the ideas and initiatives out until it is made a
grouping.

A pursuit holds no work. `slate next` never lists one, a claim on one is
refused with 422 before anything is taken, and a reorder refuses it. It lends no
score, because the score stays on the work it holds and a pin moves a pursuit's
work. `slate totals` on a pursuit sums each idea and initiative in it, as
[totals.md](totals.md) gives.

`GET|POST /pursuits` and `GET|PATCH /pursuits/{ref}` serve it, with
`slate pursuits create|edit|list|show|complete|drop|shelve|reopen`, the
initiatives' verbs. Every read of a pursuit carries its free issues as
`issues`, beside `ideas` and `initiatives`, and its `roadmap`. The list reads the
active ones unless `status` asks for another or `all`, and its header counts the
active ones, so spreading thin shows. Nothing deletes a pursuit. A drop keeps
it, with why.

`slate show` of a pursuit and `slate pursuits show` print a line per
initiative in it, whatever its status, with its open, done and canceled issues
and each step checked on it:

```text
  initiatives:  #4 Load the events into the warehouse (active) · 2 open, 2 done, 0 canceled · ✓shape 11-10  ✓design 11-10
                #21 Audit the cluster roles (completed) · 0 open, 2 done, 0 canceled
```

So a low-scored initiative is found and counted from the effort it serves. The
CLI reads the lines from `GET /initiatives?pursuit=<n>&status=all`, and `--json`
prints the pursuit's resource, which carries them as `status.initiatives`. The
rows are one section of the show, so a failed read prints each initiative by
number and name and warns why. An idea in it prints by number and name.

A pursuit's writes from when the kind was named `direction` sit in the audit
trail under the tables they went to: `directions` for the pursuit's own, and
`record_directions` for each placement. Neither table exists, so no foreign
key leads to those rows. `services/record_changes.py` links them to a pursuit
and its records by hand, matching on the id and number that each pursuit kept.
So `slate show` of a pursuit prints those writes among its changes, each
placement under the pursuit's name.

- *Rejected:* a pursuit as a tag. A tag is a category that never ends. A
  pursuit closes, says what it means and what measures it, and carries its own
  discussion.
- *Rejected:* a membership keyed on the pursuit's number. `records.number`
  would accept an issue's number as a pursuit, and only `pursuits.id`
  makes the database refuse it.
- *Rejected:* placing an issue inside an initiative in a pursuit itself. It
  moves with its initiative, so its own membership would go stale on a move.
  An issue in no initiative has nothing to read, and every one scored −1 on
  the focus factor (`docs/weights.md`) until it could hold its own.

## A pursuit's roadmap is its memberships in phases, set whole under the version it read

A roadmap orders some of a pursuit's members in phases, so the work in one phase
finishes together before the next starts. slate orders `slate next`, so slate
owns the order as typed data. `pursuit_phases` holds one row per phase, keyed on
`(pursuit_id, position)`, with `ends_when`, the condition that ends it in words.
`position` runs 1, 2, … in the order the phases run. A member's
`record_pursuits` row names its phase in `roadmap_phase`, a key onto that table,
and null for a member outside the roadmap.

A roadmap entry is a membership with a phase, so every refusal of a membership
covers it:

- **A roadmap takes the members a pursuit takes**: an idea, an initiative or an
  issue in no initiative. An issue inside an initiative moves with its
  initiative, so a set naming one answers 422 naming the initiative. An idea
  sits in a roadmap as work not yet shaped into an initiative or an issue.
- **A completed or dropped pursuit takes no new entry**, as it takes no new
  member. The set answers the membership's 409.
- **A record sits in at most one roadmap**, through the partial unique index
  `uq_record_pursuits_one_roadmap`, while it may join several pursuits. A set
  naming a record another roadmap holds answers 409 naming that pursuit.
- **An issue joining an initiative leaves its roadmap.** Its pursuits drop as
  they do today, and its phase goes with the row. The join's `pursuits_dropped`
  warning names the place.
- **A write removing a membership takes its place**, and warns
  `roadmap_entry_dropped`. So does deleting a record that holds a place.
- **A fold carries the place** where the kept record sits in no roadmap, and
  answers `roadmap_entry_moved`. Where the kept record sits in one, the folded
  record's place drops, with a `roadmap_entry_dropped` warning naming both.

`PUT /pursuits/{ref}/roadmap` applies the roadmap whole in one transaction, as
Kubernetes applies a manifest, and `slate pursuits roadmap set <pursuit> --file
<yaml> --version <v>` sends it. The file holds the phases in the order they run:

```yaml
phases:
  - ends_when: every CI job runs on one identical node shape
    records: [6066, 6150]
  - ends_when: every app deploys one way, through Flux
    records: [3354, 6071]
```

The body names the `version` it read, and a set naming another answers 409.
No claim guards a pursuit, so the version keeps two writers from dropping each
other's phases. A set moves the version by one. The trigger
`move_roadmap_version` on `record_pursuits` moves it for every other write that
adds, moves or removes a place: a membership edit, an issue's join, a fold and a
record's delete among them. So a set that read the version before them fails,
rather than putting the record back. One such write can move the version more
than once, because the trigger moves it for each row, and a reader only compares
versions. The pursuit's row is locked for the set, and each named record's
`records` row, so two sets take turns, and so do a set and a fold.

A set naming an older version answers as applied, and changes nothing, where
the roadmap already reads as it asks: the same conditions, in order, each with
the same records. So a send that the CLI's transport repeats after a lost
answer reads as the one that applied, rather than as a 409.

A record the set names that is not yet in the pursuit joins it, with a
`pursuit_joined` side effect. One it leaves out stays in the pursuit outside the
roadmap, with `roadmap_entry_left`. Each issue and initiative newly in the
roadmap is marked to be checked next through the checks' request, with
`check_requested`, so the recheck job checks it against the fleet and rewrites
its description to today. An idea is not marked, because only issues and
initiatives are checked. An empty `phases` clears the roadmap, and every phase
names at least one record. `slate pursuits roadmap set` refuses a file with no
`phases` key, an empty one included, so a producer that printed nothing clears
nothing.

`GET /pursuits/{ref}/roadmap` reads the roadmap alone, and every pursuit read
carries it as `roadmap`. `slate pursuits roadmap show --json` prints it, as
`cli/internal/cli/pursuit-roadmap.schema.json` describes it:

```json
{
  "pursuit": 2985,
  "version": 3,
  "current_phase": 1,
  "measure_holds": null,
  "phases": [
    {
      "position": 1,
      "ends_when": "every CI job runs on one identical node shape",
      "is_closed": false,
      "records": [
        {"number": 6066, "kind": "initiative", "title": "…", "status": "active",
         "is_open": true, "stage": "build", "held_by": "claude-code/6bd772aa-…"}
      ]
    }
  ]
}
```

Each phase lists its records in number order. A phase closes once every record
in it closes, by the rule every read across kinds asks, so a phase holding an
idea stays open until the idea becomes an initiative or an issue. The current
phase is the lowest one holding an open record, and `current_phase` is null
where every phase is closed or none exists. `stage` is a record's furthest
checked step, and `held_by` the holder of its live claim. `slate pursuits show`
prints the roadmap with its version and the current phase, each record with its
kind, its status and its step. A pursuit with no roadmap names the set command,
and one whose phases have all closed prints `measure_holds`. That field is true
once the pursuit completed, false while a measure names it and it has not, and
null where nothing measures it. A pursuit completes once its measure holds, so
its status is slate's reading of that.
`slate tui`'s pursuits tab draws each pursuit's phases in its panel.

Dependencies stay `slate dependencies` edges, between issues in different
initiatives too. The roadmap says what to finish together, and an edge says what
cannot start first.

- *Rejected:* the roadmap as fields of the pursuit's `plan` document. slate reads
  nothing in a document's fields, so `slate next` would parse a document that two
  programs read, and no key would hold each number to a real record.
- *Rejected:* a separate `pursuit_roadmap_entries` table. Nothing would tie an
  entry to a membership, so a finished pursuit's refusal and an issue's join
  would each miss it.

## Every write answers what it wrote and what else it did

A write answers an envelope, never the bare record:

```json
{
  "issue": {"number": 412, "status": "open"},
  "side_effects": [
    {"code": "ancestor_reopened", "message": "Reopened #398, because ...", "record": 398}
  ],
  "warnings": []
}
```

The key holding the record is named for what was written, such as `issue` or
`claim`. A side effect is a change that the write made beyond its
request. A warning is a condition that did not stop the write. Each entry
carries a `code` on which a client branches, a `message` for a person, and the
number of the record it concerns.

So nothing that a write changes is left for the caller to discover. A handler
takes the `Effects` dependency from `services/write_effects.py`. It calls
`did()` for each change beyond the request and `warn()` for each condition, then
answers through `effects.answer()`. `WriteEffectCode` holds every code.

The CLI prints the record's line, then each side effect indented under it.
Warnings go to stderr as `Warning: <message>`, under `--json` too. `--json`
prints the write's answer under the resource media type, `{"resource",
"side_effects", "warnings"}`, where the write is on an idea, initiative, issue,
pursuit or worklog. Any other write prints its whole envelope.

This is the mutation payload GraphQL APIs answer with, and the stderr warnings
kubectl prints from the API server.

- *Rejected:* response headers, which is where Kubernetes sends warnings. A
  header holds a string, so a client would parse the record number back out
  of the message.
- *Rejected:* a log line alone. The caller never sees it.

## Under the resource media type, every record answers as a resource

Under `Accept: application/vnd.fleet.resource+json`, every route that answers
an idea, initiative, issue, pursuit or worklog answers it in the fleet's
resource shape. Each other request gets the default answer. The resource media
type never changes that answer, because readers on older releases decode it
with no version check.

The request asks for the resource when `Accept` weighs the media type above
zero and at least as high as `application/json`. The answer's `Content-Type`
names the media type it holds. Each answer keeps one shape per media type:

| Answer | Under the resource media type |
| --- | --- |
| One record | the resource |
| A list | `{"items": […]}`, for ideas `{"items": […], "ended": […]}`, and for records and worklogs `{"items": […], "feed_cursor": "…"}`, the change feed's cursor before the read, as [change-feed.md](change-feed.md) says |
| A write | `{"resource", "side_effects", "warnings"}` |
| One embedding whole records, such as `GET /queue` | its own keys, with each record as a resource under `resource` |
| One embedding a record summary, such as a claim | unchanged, with the summary under `record` |

```json
{
  "schema_version": 1,
  "kind": "issue",
  "name": "slate/records/4048",
  "metadata": {
    "created": "2026-11-30T14:02:11Z",
    "updated": "2026-12-01T09:40:00Z",
    "owners": ["slate/records/4040"],
    "relations": [{"type": "DependsOn", "name": "slate/records/4001"}],
    "identifiers": {"slate-record": 4048, "flow": "7c1e…", "repo": "slate"}
  },
  "spec": {"title": "…", "description": "…", "depends_on": [{"number": 4001, "holds": "start"}]},
  "status": {
    "state": "open",
    "conditions": [
      {"type": "Ready", "status": "False", "reason": "DependencyOpen", "message": "waits on 4001"},
      {"type": "Held", "status": "False", "reason": "NoClaim"},
      {"type": "NeedsPerson", "status": "False", "reason": "NothingAsked"}
    ],
    "blocked_by": [{"number": 4001, "title": "…", "through_initiative": null}]
  }
}
```

Every key of the default answer lands at one path:

- **`spec` holds what an author sets**: the title, description, acceptance,
  labels, tags, refs and dependencies.
- **`status` holds what slate derives**: the state, the conditions, the claim,
  the score and the counts.
- **`metadata` holds the times, the owners and the relations.** An issue is
  owned by its initiative and its parent. Initiatives and ideas are owned by
  their pursuits. The relations are `DiscoveredFrom`, `DuplicateOf`,
  `DependsOn`, `MergesAfter`, `FoldedInto`, `PromotedTo` and a worklog's
  `Follows`. `identifiers` takes its key names from the library's
  `identifiers-shared-across-stores-schema.json`.
- **Some keys move under another name**, such as `status` to `status.state`
  and an initiative's `name` to `spec.title`. `RENAMED` and `RENAMED_BY_KIND`
  in `tests/api/test_resource_answers.py` list every one. The key-mapping test
  fails on a move that they lack.
- **`status.children` is what the record produced**, as the shape defines it.
  It holds each pull request that a worklog on the record linked, as
  `github/<owner>/<repo>/pulls/<n>`.
- **A worklog is named `slate/worklogs/<n>.<seq>`.**
- **A read of one record composes it whole.** `GET /records/{number}` and each
  kind's read by id carry the score, the estimate, `?changes=<n>` latest
  changes as `status.changes`, an initiative's unclosed issues as
  `status.issues` and a pursuit's initiatives as `status.initiatives`.
- **Each score fact has one path.** The status carries the score's standing
  flat, as a list item does: `effective_band`, `placed_score`,
  `score_inherited_from` and the rest. `status.score` holds only how the score
  was reached, such as its `factors` and `note`.
- **A list item carries only the fields of the default list item**, beside its
  conditions and what the envelope derives. A test fails on any other field,
  because a list read is the API's largest answer.
- **`GET /ideas` answers `{"items": […], "ended": […]}` under the resource
  media type.** `items` holds the open ideas as resources. An ended idea's
  number names the record it became, or a number that a fold retired, so no
  idea resource can carry it. `ended` holds each ended idea as the default
  answer holds it. Its `became` says how it ended, the kind, number, title and
  status of what it became, and when.

### Conditions are derived on every read

No condition stores when it last changed. Most change with nothing written,
as when a dependency closes or a deferral day arrives.

| Type | Kinds | Reasons |
| --- | --- | --- |
| `Ready` | issue, initiative | `Closed`, `Incoming`, `InitiativeShelved`, `DependencyOpen`, `InitiativeWaits`, `ChildrenOpen`, `Deferred`, `WaitsOnEvent`, `Claimed`, `NothingBlocks`: the first that holds. An initiative carries `Closed`, `InitiativeShelved`, `DependencyOpen`, `Claimed` and `NothingBlocks` alone |
| `Held` | idea, initiative, issue | `LiveClaim`, `NoClaim` |
| `StillHolds` | initiative, issue | one per check verdict, and absent until a check reads the record |
| `NeedsPerson` | idea, initiative, issue | `ClaimWaitsOnPerson`, `NothingAsked` |
| `FitsOneSession` | issue | `NoCostRates`, `NoEstimate`, `SplitPricesBelowWhole`, `WholePricesBelowSplit`: the issue whole priced against its two halves at the cost rates in force, as [weights.md](weights.md) says |

`first_ready_reason` in `services/issue_readiness.py` is the readiness
predicate of an issue. `first_initiative_ready_reason` beside it is that of an
initiative. `measure_readiness` puts an issue in `ready` when
`first_ready_reason` answers `NothingBlocks`. `IssueReadiness.ready_reason` calls the same function.
So `NothingBlocks` names exactly the issues that `is_ready` marks ready. A
merge-only edge names no reason. A blocked issue's message names each record
from `blocked_by`.

`initiative_is_ready` answers an initiative's `is_ready` from
`first_initiative_ready_reason`. That predicate answers `Closed` for a
completed or dropped initiative, and `InitiativeShelved` for one that is not
active. It answers `DependencyOpen` while any record in `depends_on` is open,
by that record's own kind. It answers `Claimed` where only a live claim holds
the initiative. So a reader that admits the claim's own holder reads `Claimed`,
and needs none of slate's rule. A `DependencyOpen`
message names each open record that the initiative waits on, and `Claimed`
names the claim's holder. A list across kinds reads every listed initiative's
waits in one query.

`FitsOneSession` moves whenever slate writes an issue a later estimate, and so
does the issue's `status.estimate_id`. An upkeep finish and a summed step on
an initiative each write one with no write to the issue. An estimate is no
trail row, so the change feed names no change to the issue then. To track
estimates, compare `estimate_id` across list reads instead. A push to
`PUT /cost-rates` moves the condition on every issue at once. That push is a
trail row on `cost_rates`, and no issue's.

`record_conditions` builds each kind's conditions from `CONDITION_KINDS`. That
table is generated from the library's `x-kinds`, so a kind takes a new type
when the library's copy does.

### The schemas are the library's

slate holds byte copies of four library schemas in
`src/slate/schemas/fleet_library_copies/`:

- `resource-shape-schema.json` is the envelope.
- `resource-condition-types-schema.json` gives each condition type, its
  reasons and its kinds. `tools/write-api-spec` generates
  `resource_condition_types.py` from it, and the spec check fails a stale one.
  slate types `Condition.type` as that `ConditionType`, so it builds only
  the library's types. The OpenAPI document publishes the field as an open
  string, because the library adds types. A closed enum would fail the
  breaking-change check on each one.
- `service-resource-collections-schema.json` gives each collection's name
  template. `schemas/resource_collections.py` reads the templates from it, so
  slate spells no name itself.
- `identifiers-shared-across-stores-schema.json` gives each identifier's key
  and pattern.

`tests/api/test_resource_answers.py` validates every served resource, name and
`metadata.identifiers` against these copies. To take a library change, copy
its file again.

A route serves the resource through `src/slate/api/resource_answers.py`:

```python
@router.get('', response_model=list[schemas.Issue], status_code=status.HTTP_200_OK)
@serves_resource(IssueResourceList)
def read_many(session: DbSession, shape: Shape, ...) -> list[schemas.Issue] | Response:
    ...
    return shape.answer(issues)
```

The OpenAPI document then lists both media types under the route's status, so
the generated client decodes each answer into its own field. When every field
of the declared schema is a list, as in `{"items": […]}` or the queue's two
lists, the answer is written one record at a time. Its keys come from the
schema.
`tests/api/test_resource_answers.py` writes each kind of answer to
`tests/api/testdata/resource-answers.json`. client/'s suite decodes every one
into its generated type and refuses any key that the type lacks.

This is the Kubernetes object, with its `metadata`, `spec`, `status` and
conditions, served by HTTP content negotiation as GitHub serves
`application/vnd.github+json`.

- *Rejected:* a `?format=resource` parameter. The library's API standard
  picks the media type by `Accept`, never by a filter.
- *Rejected:* changing the default answer. Every released CLI decodes it.

## A read's `fields` names the parts it answers, and a record read composes only those

A whole initiative read runs past 100 KB, and most callers want its title and
state. `fields` takes a comma-separated list, and each item is one of three
things:

| Item | Example | Names |
| --- | --- | --- |
| A path | `spec.title`, `status.claim`, `metadata.owners` | one key of a resource's section, or one top key of a default answer. A deeper path, such as `status.score.factors`, cuts inside that key |
| A field group | `ScoreStanding`, `RecordParts`, `BoardCounts` | each key of a class in `FIELD_GROUPS`, at every place the answer carries it |
| A set | `header`, `header-and-description` | a list of paths and sets, from `SETS` |

`header` is `spec.title`, `status.state`, `status.conditions`, `status.claim`
and `metadata.owners`. `header-and-description` adds `spec.description`,
`spec.acceptance` and `spec.footprint`. A set keeps only the members that the
route's kinds answer.

`api/field_selection.py` parses and cuts. Each route that takes `fields`
declares what it cuts:

- **A route serving the resource media type cuts each resource under it**, and
  only under that media type. Each cut resource keeps the keys that the shape
  requires: `schema_version`, `kind`, `name`, `metadata.identifiers`, `spec`
  and `status`. So does each resource it embeds, such as an initiative's
  `status.issues`, so a cut title still says which issue holds it. These
  routes take `fields`: `/records`, `/records/{number}`, `/issues`,
  `/issues/{id}`, `/initiatives`, `/initiatives/{id}`,
  `/initiatives/progress`, `/ideas`, `/ideas/{id}`, `/pursuits`,
  `/pursuits/{ref}`, `/queue`, `/worklogs`, `/worklogs/{name}` and
  `/worklogs/current`.
- **An edit of an issue, initiative or idea cuts the record it wrote**, as
  the read at its path does: `PATCH /issues/{id}`, `/initiatives/{id}` and
  `/ideas/{id}`. Its `{"resource", "side_effects", "warnings"}` answer keeps
  both lists whole. slate's CLI edits name only what they print, such as
  `spec.title,status.state`, so a plain edit derives no score, readiness or
  estimate. A write that reads its record first reads it the same way, cut to
  what it checks: `issues complete` asks for `status.state`, a footprint edit
  for `spec.footprint`, and a delete's prompt for `spec.title`. A PATCH naming
  no `fields` composes whole, and `--json` asks for that. `GET /vocabulary` lists the read at each path, and the edit takes the
  same paths.
- **A route with only a default answer cuts that answer's own keys**, under
  `application/vnd.slate.selected-fields+json` where `Accept` names it. These
  are `/initiatives/board`, `/queue/board`, `/repos/board`,
  `/initiatives/shared-paths`, `/initiatives/{id}/steps`, `/issues/{id}/steps`,
  `/totals`, `/focus`, `/vocabulary`, `/claims`, `/documents`, `/forecasts`
  and `/records/placed-scores`.

**`application/json` answers whole on every route, `fields` or not.** A
generated client decodes it by the schema its OpenAPI entry declares, which
requires keys that a cut leaves out. api-design.md's rule on one JSON type per
media type asks for the same. An unknown item is still refused under plain JSON.

**Each cut answer carries `Slate-Fields`, the paths it was cut to.** An API
older than `fields` ignores the parameter and answers whole with a 200. So
slate's CLI fails a `--fields` read whose answer lacks the header, rather than
print a whole answer as a cut one. The OpenAPI document leaves the header out, as
it leaves out `ETag`. A declared header turns each generated strict-server answer
type into a struct, and every fake built on those types would have to follow.

A read of one record asks for its latest changes with `changes=<n>`, which
selects `status.changes`. `fields=status.changes` alone answers 422 with code
`changes_count_required`, because the count has nowhere else to come from.

An item that the route answers nowhere answers 422:

```json
{"error": "Unprocessable Content",
 "message": "'spec.nonesuch' names no field this route answers. It takes paths metadata.created, …; groups …; sets header, header-and-description",
 "code": "unknown_field", "field": "spec.nonesuch"}
```

A path that one of the route's kinds answers is accepted, and a resource of
another kind leaves it out. `GET /vocabulary` serves what each route takes,
under `fields`:

```json
{"kinds":  [{"kind": "issue", "paths": [{"path": "status.score", "needs": ["score"]}, …]}, …],
 "groups": [{"name": "ScoreStanding", "keys": ["effective_band", …]}, …],
 "sets":   [{"name": "header", "members": ["spec.title", …]}, …],
 "routes": [{"route": "/records/{number}", "cuts": "resource", "media_type": "application/vnd.fleet.resource+json",
             "kinds": ["issue", "initiative", "idea", "pursuit"]}, …]}
```

### A composer asks the selection which derivations it needs

Each path declares the derivations that compose it, from
`services/read_derivations.Derivation`: `score`, `estimate`, `readiness`,
`parts`, `changes`, `issues`, `initiatives`, `pull_requests` and `spend`. Each
kind's `FieldSpace` declares them. `spec` and `metadata` are stored, so their
paths need nothing. A `status` key that its space does not declare needs every
derivation, so a key added to a resource composes whole until it is declared.
A section path, such as `status`, needs everything under it.

The handler hands `selection.needs` to its composer. Each composer reads a
derivation through its `_if` function, such as `record_scores.scores_if` or
`record_parts.record_parts_if`. That function returns the empty stand-in where
`needed` lacks the derivation.

A skipped derivation leaves an empty stand-in, such as
`IssueReadiness.not_measured()`. Every key that the stand-in leaves wrong lies
outside the selection, and `tests/api/test_field_selection.py` reads each path
alone against the whole answer to hold that true. A request with no `fields`
needs every derivation, so every composer answers as it did before.

A list route composes every derivation. Its order and its filters read scores
and readiness, so `fields` cuts its bytes and leaves its composition whole.
`conditional-reads.md` says how a selection narrows the tag.

`GET /issues` composes one part only where `fields` asks for it:
`status.estimate`, every estimate of each issue on the page. The route reads
them in one query. A list read whole leaves the key out, because each row would
carry every estimate its issue was ever given. The handler tests
`selection.selects('status.estimate')`, since its `always` puts every
derivation in `selection.needs`. A row with no estimate leaves the key out.

## Each growing list answers one page and links the next

`GET /issues`, `GET /initiatives`, `GET /queue` and `GET /worklogs` list
collections that grow with use. Each takes `limit` and `page_token`, under
either media type:

- `X-Total-Count` counts the rows that match across every page.
- `Link: </api/v1/issues?...&page_token=...>; rel="next"` names the next page
  while rows remain, as RFC 8288 and GitHub's REST API do. A page with no
  `Link` is the last.
- `page_token` is opaque to a client. It holds the next page's offset and a
  digest of the keys of every row before it. When those rows moved, because one
  before the cut closed, was filed or was placed again, the route answers 410
  with `code: page_moved`. The client reads the list again from its first page,
  as a Kubernetes client lists again after an expired `continue`.
- On `GET /queue` the page cuts `queue`, and `claimed` comes whole on every page.
- With no `limit`, a route answers a page of `PAGE_ROWS_MAX` rows. A larger
  `limit` answers 422 and names the maximum, so no reader takes a cut page for
  the whole list. Stripe refuses an over-large limit the same way.
- To read the whole list, follow `Link` until a page carries none. That holds
  for the CLI and for any program reading a route directly.

`services/row_pages.py` holds the contract. The four routes take `PageLimit`
from `services/row_limit.py`, so a bound on a page reaches no other route.
A page holds at most `PAGE_ROWS_MAX` rows, set there. `GET /issues` and
`GET /worklogs` order a light key for every matching row, cut the page from
those keys, and load only the page's rows whole. `ListedIssue` in
`services/issue_views.py` names the columns that `GET /issues` reads for every
row. `GET /queue` builds an issue row's record only for a row on the page or in
`claimed`. `GET /initiatives` loads every row and builds a view only for the
page. `docs/api-memory.md` gives what that saves.

The CLI reads a list a page at a time and joins the pages as one answer. Each
request asks for `PageRows` rows at most, copied from `PAGE_ROWS_MAX`.
`TestVocabularies_EachCopyHoldsWhatTheAPITakes` holds the two together. `--json`
prints the joined answer as the API would have sent it whole: the paged list
joined, and every other key from the first page. So a worklog list's
`feed_cursor` is where the feed stood before the first read. An unset `--limit`
reads every page. When a walk meets `page_moved`, the CLI reads the list again
from its first page. After `pageWalks` tries it fails, naming the route.

Against an API older than paging, the CLI sees no count and no `Link`. A first
page that comes back full then sends one more read, with the caller's own
limit. Where that read fills the limit, the CLI says more rows may remain, as
the worklogs tab reads it.

- *Rejected:* an offset alone. When a row before the cut closes or moves, every
  later row shifts by one. The next page then repeats or skips a row. Neither
  page says so.
- *Rejected:* a keyset cursor on the list's own order. The issue list orders by
  placed score and queue slot. A write moves both. When a row's key moves past
  the cursor, the next page skips that row with no sign.
- *Rejected:* holding each walk's order on the server between its pages, as an
  Elasticsearch point in time does. Each walk in flight would hold its readiness
  and scores, about 20 MiB at 5,100 issues. `docs/api-memory.md` weighs that
  against the pass that each page runs again.

## A new record reading like an open one files anyway, with a warning naming it

Creating an issue, an initiative or an idea compares its title with every
open record's: unclosed issues, initiatives not finished, and ideas not
promoted. Each match warns `possible_duplicate`, most alike first, up to
`MOST_NAMED` of them. The record is filed whatever the warning says, because a refusal would
make whoever files it ask again to file work they already checked.

Likeness is the Dice coefficient over the stemmed words of two titles: twice
the stems they share, over the stems the two hold. Postgres' `english` text
search configuration stems and drops stop words, so `transcripts` meets
`transcript` and `the` counts for nothing. A pair at `DUPLICATE_LIKENESS` or
above warns. `services/likely_duplicates.py` holds both values. Two issues whose
footprints share no repo are different work, so they are never compared. An
issue reaching no repo, an idea and an initiative are compared with
everything. An issue filed under an initiative is never compared with that
initiative, because it shares the initiative's words by design.

The bar was set by replaying each filing in a tracker of about 1,900 issues
against the issues open when it was filed. The figures hold for the stemming
and the Dice measure above, so a change to either moves them:

- Of four pairs labeled duplicates, two shared their wording and scored 0.48
  and 0.57. The other two were worded apart, at 0.15 and 0.26, so no bar on
  words reaches them.
- At 0.45, about 7% of filings warn when only the same repo is compared, and
  about 13% across every repo. At 0.50, about 5% and 10%.
- Titles built from a template, such as a series of guides each naming its
  subject, are the floor of that noise.

- *Rejected:* trigram similarity, `pg_trgm`. It needs an extension, and its
  scores separated the labeled pairs from the rest no better.
- *Rejected:* matching every word, as search does. A reworded duplicate shares
  most words but rarely all.
- *Rejected:* embeddings. Two of the four labeled pairs need meaning to match,
  and slate holds no model to embed with.

## Deleting a record deletes its number

The delete endpoints delete the `records` row. Every kind's table references
it with `ON DELETE CASCADE`, so the kind's row goes with it, and with that row
whatever cascades from it. The record's artifacts are deleted first, because
their key refuses the cascade.

A delete answers the envelope too, with the record as it stood under `deleted`.
Its side effects name what went with it and each other record it changed:

| Code | When |
| --- | --- |
| `claims_deleted` | the record had claims, live or ended; they go with it |
| `worklogs_deleted` | the record had worklogs; they go with their spans and links |
| `documents_deleted` | the record had documents; they go with every version |
| `artifacts_deleted` | the record had artifacts; they go with every version and its bytes |
| `artifact_unlinked` | a version on another record was built to one of them; it keeps the address it names, which no longer resolves |
| `comments_deleted` | the record or its documents had comments; they go with them |
| `checks_deleted` | the issue or initiative had checks; they go with it |
| `child_detached` | an issue's child loses its parent |
| `dependency_removed` | an issue that depended on the deleted record, or an initiative that waited on it, no longer does |
| `issue_detached` | an initiative's issue is left in no initiative |
| `redirect_deleted` | a number was folded into the record; it goes with it and answers 404 |

It warns `deleted_anothers_claim` when another holder's live claim was on the
record.
