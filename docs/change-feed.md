# The change feed

`GET /api/v1/changes` serves the audit trail in the order its writes
committed. A reader passes back the `next` cursor of its last read as `after`,
and gets every row committed since, each once. It answers:

| Field | What it holds |
| --- | --- |
| `changes` | up to `limit` trail rows, default and cap 1000, in commit order |
| `next` | the cursor after the last row served, or `after` where none was |
| `more` | whether another row waits past `limit` |
| `epoch` | the epoch that holds the cursor |

Each row is the same `RecordChange` that `GET /records/{number}/changes`
answers, as [records.md](records.md) describes. The scope `slate.records.read`
reaches it. Every upkeep pass reads it, as [upkeep.md](upkeep.md) says.

## An `id` cursor skips a late commit, so the feed orders by transaction id under a watermark

Each trail row's `id` is drawn when the trigger inserts it. The row becomes
visible when its transaction commits. Those two orders differ:

1. Transaction A writes trail row 5, and transaction B writes row 6.
2. B commits first, and a reader serves 6 and moves its cursor past it.
3. Then A commits. Row 5 now sits behind the cursor and is never served.

So each row also stores its transaction's id, `xact_id`, as
`pg_current_xact_id()`. The feed serves only rows whose `xact_id` is below
`pg_snapshot_xmin(pg_current_snapshot())`. That is the oldest transaction
still running anywhere on the server. Every transaction below it has
committed or rolled back. No row can later appear below that line, so the
feed orders by `(xact_id, id)` and the cursor is that pair.

This is the watermark that Kafka Connect's JDBC source and Debezium's
incremental snapshots each use in some form. `test_the_change_feed_serves_a_late_commit_after_a_later_id`
holds one transaction open while a later one commits, and reads both in
commit order.

- *Rejected:* one advisory lock around every write, so `id` order is commit
  order. Every write in slate would then wait on that lock.
- *Rejected:* re-reading a window behind the cursor. The window is a guess, and
  a transaction slower than it is still skipped.

## The feed waits behind an open transaction, and `watermark_age_seconds` says for how long

While one transaction stays open, every row committed after it began waits
behind the watermark. Each request in slate commits in milliseconds, so the
feed lags by about that. `slate upkeep pending` and every brief carry
`watermark_age_seconds`: how long the oldest committed row has waited. A value
past a few seconds names a stuck transaction, which `pg_stat_activity` shows.

## `xact_id` is added bare, then given its default

PostgreSQL evaluates a default given in `ADD COLUMN` once, for every existing
row. The one-statement form would stamp the whole history with the migration's
transaction id, and the first pass would read all of it. So the migration adds
the column with no default, then sets the default in a second statement. Each
row from before the migration keeps a null `xact_id`. The feed never serves
such a row. `test_rows_written_before_the_migration_are_never_served`
migrates a database holding rows and reads the feed.

The `xid8` type is 64 bits and never wraps, so the order holds for the life
of a server.

## Restoring a dump opens a new epoch, so an older cursor answers 410

When a dump is restored into a fresh server, the server starts its
transaction ids low. Rows written after the restore would sort below every
cursor that a reader stored. None of them would be served.

Each read checks for that. It compares the trail's rows against
`pg_snapshot_xmax(pg_current_snapshot())`, the server's next transaction id.
That function reads the id without assigning one. Any row at or above it came
from another server. Where one exists, slate opens a new row in
`feed_epochs`. That epoch holds every trail row after the newest such row. An
advisory lock keeps two readers from opening two epochs for one restore.

A cursor is `<epoch>.<xact_id>.<id>`, opaque to a reader. One from an older
epoch answers 410 with `code` `feed_restored`, the new `epoch`, and `start`,
the cursor to read it from. When an upkeep pass meets a restore, the pass
reads from the new epoch's start. Its brief is then marked `restored`. Those
rows may repeat changes that an earlier pass read.
`test_a_cursor_from_before_a_restore_answers_feed_restored` moves every row
past the server's ids and reads again.

## Each trail row names the session and the pass that wrote it

- **`session_id`** is the agent session the request names in its baggage
  member `fleet.session.id`, as [tracing.md](tracing.md) describes. The CLI
  sends none when a person types a command.
- **`job_run_id`** is `upkeep/<id>` for a write under an upkeep pass, and
  `upkeep-undo/<id>` for its undo. Elsewhere it is the run a batch job binds.

So a person's own write is a row with no `session_id`, no stamp, and an
`actor` that does not start with `slate-svc-`. The upkeep holds read that, so
an agent's pass never writes over what a person changed by hand.

- *Rejected:* a `Slate-Session` header. The baggage already carries the
  session, so the same value would travel twice and could disagree.
