# Worklogs

A worklog records one go at one record: the agent sessions that worked it and
when, the commits, pull requests and landings it produced, how the work was
approached, and how the go ended. `slate worklogs` is the CLI, and the API
serves it under `/api/v1/worklogs`.

## A worklog is named for its record and its place among the record's goes

`1991.2` is the second go at record #1991. The sequence counts per record from
one, so the name says what was worked and how many times before. The API takes
the name wherever it takes a worklog: `GET /worklogs/1991.2`. `slate show
1991.2` reads it as `slate show` reads any record.

A fold moves an idea's worklogs to another record and numbers them on after
that record's last. Each old name stays in `worklog_redirects` and answers the
worklog under its new name, so `4086.1` reads as `2356.6`. A write through an
old name reaches the worklog too, because both names name one worklog. A
worklog folded twice keeps every old name, each leading straight to it. A
worklog read lists them in `former_names`, oldest first, so an import keyed on
the name replaces the row it wrote under the old one.

A worklog is a row of `worklogs` on a record number, like a claim. Its spans
are rows of `worklog_spans`, and its links rows of `worklog_links`.

## A hold opens one, and the claim's ending ends it

These open a worklog:

- **A hold.** Each claim opens its own worklog, and the hold's answer names it
  as `worklog_opened`. Every ending of the claim ends the worklog at the same
  moment with the same outcome. The one exception is `claims release
  --step-finished`. It ends the worklog `finished`. [claims.md](claims.md)
  covers those endings.
- **`slate claims advance <record> --step <step>`**, for the next step of a
  record that the session holds. It ends the claim's worklog and opens one of
  `<step>` in the same transaction, and the claim and the session move into it.
- **`slate claims adopt <record> --from <session>`**, for the claim of a dead
  session. It ends that claim and holds the record for the caller, with a
  worklog of the step that the dead session was on, or of `--step`.
- **`slate worklogs start <record>`**, for a go that no claim makes, such as
  discussing an idea. Each worklog already open on the record goes through with
  an `open_worklog` warning, since joining it may be what was meant.

A claim is on one worklog at a time, and follows the session that holds it.
Where that session starts or joins another worklog on the record, the claim
moves to it, and the answer names that as `claim_moved_to_worklog`. Joining
moves it even when the session was in that worklog already. The worklog that the
claim left keeps its state. One still open ends by hand or with its record, as
one `start` opened does.

A worklog names the one it took over from as `follows`. The worklogs that
`advance` and `adopt` open each follow the one that they end. So does one that
the holder's session starts, where the claim moves into it from another. A
hold's worklog follows none, and a join leaves `follows` as it was. So the
worklogs that one claim moves through read as a chain, whichever sessions worked
them. A new hold starts a new chain.

A worklog's `outcome` says which ending it reached:

| Outcome | Means |
| --- | --- |
| `finished` | `slate worklogs finish` ended it by hand, `claims advance` moved its claim to a later step, or `claims release --step-finished` let its claim go with the step done |
| `moved_back` | `claims advance` moved its claim to an earlier step |
| `released` | its claim was released with the step unfinished |
| `expired` | its claim's lease ran out, and it ended at the claim's `expires_ts` |
| `adopted` | `claims adopt` gave its claim to another session |
| `completed`, `canceled`, `dropped` | the record reached that closing status |
| `promoted` | the idea became an initiative or an issue under its number |

Closing or promoting a record also ends each worklog `start` opened on it.
Finishing a worklog whose claim still holds goes through with a
`claim_still_held` warning, and the claim keeps holding. Finishing one that
already ended changes nothing and warns `worklog_already_ended`.

A worklog's `state` is derived on every read, and takes a claim's three names:

| State | Means |
| --- | --- |
| `live` | unended, and its claim, if it has one, is live |
| `expired` | unended, and its claim ran out; the holder extending the claim makes it live again, and any other write that finds the claim ends both |
| `ended` | `ended_ts` is set, or its claim ended without ending it |

`models.Worklog` holds each as a predicate that reads the same in Python and in
SQL, so a read and a list filter cannot disagree.

`held_until` is derived the same way: when the worklog stopped being under way,
its `ended_ts`, else where its claim ended or ran out, and null while live.
`GET /worklogs` lists the expired and the ended by it, the latest first, so a
limit keeps the ones that stopped most recently, however long ago each started.
The live and `all` list the latest started first.

## A session is in one worklog at a time

A span says an agent session was in a worklog from `started_ts` to `ended_ts`.
A partial unique index allows one open span per session. Putting a session in
a worklog ends its open span anywhere else, and the answer names that as
`session_left_worklog`. The worklog it left keeps its state, and its claim, if
it has one, keeps holding.

So a session holding a claim on one issue, then another, leaves two worklogs.
Each lists the session with its own span, and the spans never overlap. The
second hold moved the session. `slate claims resume` on the first claim, or
holding its record again, moves it back and names that as
`session_rejoined_worklog`. `slate worklogs join <name>` moves it into any live
worklog.

Time a session spends outside any span belongs to the session alone. So
anything measured over a session, such as its tokens, splits at its span
boundaries with each moment counted once. A worklog's read sums the amounts its
sessions reported inside its spans, and [sessions.md](sessions.md) covers how
each moment reaches its span.

This is the single running timer that time trackers such as Toggl Track and
Harvest use: starting one timer stops the one running.

- *Rejected:* a span in every worklog whose claim the session holds. The spans
  would overlap, so a token spent while holding two claims would need an
  arbitrary split or count twice.
- *Rejected:* refusing a second hold while the session is in a worklog. A
  session that parks one claim while it waits on a merge holds the next.

A span in a worklog whose claim ran out ends at the claim's `expires_ts`, not
when a later write noticed.

## A commit reaches its worklog through two git hooks that call slate alone

`slate worklogs current` prints the name of the worklog that holds the session,
or nothing at all, and exits 0 either way. A `commit-msg` hook stamps the commit
with it as a trailer:

```sh
#!/bin/sh
case $(git remote get-url origin 2>/dev/null) in file:*) exit 0 ;; *:*) ;; *) exit 0 ;; esac
name=$(slate worklogs current) && [ -n "$name" ] &&
  git interpret-trailers --in-place --if-exists doNothing \
    --trailer "Worklog: $name" --trailer "Agent-Session: $CLAUDE_CODE_SESSION_ID" "$1"
exit 0
```

`--if-exists doNothing` keeps an amend from stamping a second trailer. A
repository whose `origin` has no host asks slate nothing, so a test suite
committing in fixture repositories reaches no worklog.

A hook run at `post-commit` and `post-merge` records the commit on the worklog
that holds the session as the commit is made, named by its full sha and the
repository that its `origin` names. A merge commit runs `post-merge` and never
`post-commit`, so it listens on both. `post-merge` also runs after a squash,
which passes it 1, and after a fast-forward, whose reflog subject ends
`: Fast-forward`, and neither makes a commit, so neither links one. A commit
made outside any worklog links nothing and prints nothing. A rebase makes new
shas, and each links to the worklog of the session that ran it. `--session`
defaults to that session, and the link's `linked_by` names who ran it:

```sh
#!/bin/sh
origin=$(git remote get-url origin 2>/dev/null)
case $origin in file:*) exit 0 ;; *:*) ;; *) exit 0 ;; esac
[ $# -eq 0 ] || { [ "$1" = 0 ] && ! git reflog -1 --format=%gs HEAD | grep -q ': Fast-forward'; } || exit 0
name=$(slate worklogs current) && [ -n "$name" ] || exit 0
slate worklogs link "$name" --commit "$(git rev-parse HEAD)" --repo "$(basename "$origin" .git)" >/dev/null
```

`current` reads the session from `CLAUDE_CODE_SESSION_ID`, or `--session`. With
no session, it prints nothing without asking the API. A repository whose
hooks a manager such as pre-commit installs adds these two through it, since
its install replaces `.git/hooks`. A hook declared in git config elsewhere can
run the same two commands. The trailer is the commit's own record of its
worklog, readable with `git log` and no slate. The link is slate's record of the
commit, readable with no clone. Gerrit's `Change-Id` hook stamps a commit the
same way.

## Links record what a worklog produced, and are never followed

A link is a `commit`, a `pull_request` or a `landing`, with the ref as given
and the repository it is in. slate stores the ref and never resolves it. A
worklog that ended still takes a link, since a pull request lands after the
claim that made it is done. Linking the same ref twice changes nothing and
warns `already_linked`. A service client links only to a worklog it opened.

A commit link with a repo grows the footprint of its worklog's issue, in one
upsert. A repo the issue does not reach joins it, with the commit's sha as its
`joined_by`. Each path in `paths` that no path of that member covers joins the
member, and `footprint_grew` names what changed. A path that the grammar
refuses is left out, and `path_refused` names it, so the link still lands. On
a repo the issue already reaches, a commit naming no path that its member
lacks, as a merge does, changes nothing. On a repo it does not reach, the repo
still joins, with no paths. The link stores none of the paths. An initiative's worklog grows nothing, because an initiative
holds no footprint. `slate worklogs link --path` sends the paths, one per
changed file.

A worklog's `stage` is the furthest it reached, derived on every read:
`started`, then `planned` once it wrote a plan document, then `committed`,
`pull_request` and `landed` as its links reach them. Its read lists every
document version written in it as `document_versions`, each with its `fields`.
[documents-and-comments.md](documents-and-comments.md) covers how a version
names its worklog. It lists as `waits` each wait that began while its claim was
on it, so a wait that began on a preflight worklog stays on that worklog after
the claim moves to build.

## A worklog names the step of its record's life it performed

A worklog's `step` is one of the rows of `worklog_steps`, such as `design`,
which `slate vocabulary` lists in `position` order with each description.
`slate claims hold <record> --step <step>` sets it on the worklog that the hold
opens, `slate claims advance <record> --step <step>` on the one that the move
opens, and `slate worklogs start <record> --step <step>` on one with no claim.
`slate worklogs edit <worklog> --step <step>` corrects it, and `--step ""`
clears it. No step is required. Both writes refuse a field they do not name
with a 422, so a client sending one learns it was not applied.

A hold of a record that its holder already holds opens no worklog, so it keeps
the step the claim's worklog has. Where that worklog is open and carries the
step asked for, the `already_held` warning says so. Where it names no step, the
warning names the edit that sets it. Where it carries another, or has ended,
the warning names `slate claims advance <record> --step <step>`, which opens a
worklog of that step and moves the claim and the session to it.

Once a worklog of a step ends with its go done, the step reads as checked on
its record. These outcomes mean the go was done:

- `finished`, by hand, by a move forward, or by a release with `--step-finished`
- `completed`, when the record completed
- `promoted`, when the idea was promoted

These outcomes check nothing:

- `released`, because a release hands the step back unfinished, as a build
  coordinator does at each phase's end
- `expired`, because a claim that ran out ended nobody's go
- `dropped` and `canceled`, because the record abandoned it
- `moved_back`, because the holder went back to an earlier step and left this
  one unfinished
- `adopted`, because the session that worked it died before it finished

An initiative's read derives `steps`, each checked step from its latest such
worklog: the worklog's name, when it ended, and the first session in it. A
promoted idea keeps its number, so the steps it went through are the
initiative's own. It derives `stage` as well, the furthest
checked step, or `idea` before any. [issues.md](issues.md) covers how the
initiative reads print them. Nothing is read from a document's text, so a retro
document checks `retro` only through a worklog of that step.

A step the initiative marks as not planned is a fact apart from its checks.
`shape`, `design` and `retro` can be marked, and `preflight` and `build` never
can. Marking one never unchecks it, and a worklog of a marked step still checks
it. [issues.md](issues.md) covers the marks and how `next` skips them.

## A worklog holds no estimate, because slate estimates each record itself

slate estimates each record itself ([weights.md](weights.md)), and a record's
read serves that estimate at `status.estimate`. So a worklog carries no
estimate of its own: `PATCH /worklogs/{name}` takes only `step`, and
`slate worklogs edit` takes only `--step`. The warehouse's `otel.worklogs`
keeps each older preflight estimate that fleet's import read while worklogs
held one.

## `--since` lists only the worklogs that read differently than they did at a time

Some readers keep a copy of every worklog, as a warehouse import does. Such a
reader asks for what moved rather than for the whole list:

```bash
slate worklogs list --state all --since 10m --json
slate worklogs list --state all --since 2026-12-25T07:40:00Z --json
```

The API takes the instant as `changed_since`. A worklog changes after it ends:
a session reports its tokens later, a pull request lands, its record's status
moves. No column stores when a worklog last changed, and its parts sit in
several tables. The audit trail holds every write to each of those tables. So
the read derives its answer from the trail. `worklog_parts` in
`services/changed_since.py` holds one part for each input. Each part names
the tables that it follows writes to. The tables under a worklog come from the
schema's cascading keys. The change feed reads the same keys.
`test_changed_since_follows_every_table_that_the_views_read` runs the view and
fails on any table that no part names.

| Part of the worklog | What moves it |
| --- | --- |
| its own fields | any write to its row |
| spans, links, former names | any write to one of its spans, links or redirects |
| claim | any write to its claim |
| waits | any write to one of its waits, or to one of its claim's |
| amounts | each usage report from a session with a span in it |
| document versions, and the `planned` stage | each version written in it, and each move or rename of a document that it wrote in |
| record | any write to its record's title, name, status or kind |
| `follows` | each fold that renames the worklog before it |
| state, `held_until`, each span's end | its claim running out, with no write |

The last row is read from the claim's `expires_ts`: an unended claim whose
expiry falls between the time and now. The change feed names no such worklog,
because no row was written.

**The caller asks from a little before its last read.** Each trail row's
`changed_ts` is when its transaction began. When a transaction began before
the time and committed after the caller's last read, the list leaves its write
out. So the caller asks from earlier than its last read, by more than the
longest that a writing transaction runs. No setting in slate bounds that
length. The overlap costs the caller rows that it already holds.

**The answer carries the instant back as `Slate-Changed-Since`.** When the API
predates the filter, it ignores `changed_since` and answers every row. The CLI
reads the header, and fails where `--since` was sent and no header came back.

**After a restore, the caller reads the whole list again.** Restoring a dump
undoes each write made after it, and removes that write's trail row too. The
caller's copy still holds those writes. The trail no longer names them, so the
filtered list never answers them. The change feed answers 410 `feed_restored`
at that point, as [change-feed.md](change-feed.md) describes. The filtered
lists carry no such signal.

The list takes no `--until`. Each row reads as it stands now, so no read
answers what had changed by an earlier time.

- *Rejected:* an `updated_ts` column on the worklog. Every write to each of
  those tables would have to advance it. When a write path forgot, the list
  would leave a row out with no error.
- *Rejected:* more worklog events on the change feed. No row is written when a
  claim runs out, so a follower would still list every worklog to find those.

## A service writes worklogs under its own client id

`slate.records.read` reaches every worklog read. `slate.worklogs.write`
reaches starting, joining, linking, editing and finishing. A scoped client
starts a worklog under its own client id, and writes only to a worklog that id
opened. Joining another's would stamp that session's commits onto it. A hold's worklog comes with the hold, under
`slate.claims.hold`.

`slate.worklogs.observe` reaches joining alone, and joins any live worklog. It
is for a session that commits nothing, such as a pull request's reviewer. Such a
session has no commit to stamp, and joining is how its tokens land on the work
it served. Its token cannot start, link, edit or finish a worklog.

Deleting a record deletes its worklogs with their spans and links, and the
answer names them as `worklogs_deleted`.
