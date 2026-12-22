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
behind the watermark. The feed lags by as long as the oldest open transaction
has run. `slate upkeep pending` and every brief carry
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

## Under `Accept: application/cloudevents-batch+json` the feed answers an event for each resource that a row changed

Asked for `application/cloudevents-batch+json`, the same read answers a JSON array of
CloudEvents 1.0 in batch mode, one `ResourceChangedEvent` for each record or
worklog that a row changed:

| Attribute | What it holds |
| --- | --- |
| `specversion` | `1.0` |
| `id` | `<epoch>.<trail row id>/records/<number>` or `<epoch>.<trail row id>/worklogs/<worklog id>` |
| `source` | `slate` |
| `type` | `slate.resource_changed` |
| `subject` | the resource's name as it stands, such as `slate/records/4048` or `slate/worklogs/4941.3` |
| `time` | when the row was written |
| `datacontenttype` | `application/json` |
| `feedcursor` | the cursor after this event's row. A reader stores it to resume there |
| `data` | the `RecordChange`, with `is_own_row` set for that resource |

One row can change two records, as a dependency does, so `id` names the
resource beside the row. It names a record by its number and a worklog by its
own id, which no rename changes. The epoch keeps a row id reused after a
restore from repeating an id. So one row answers one id, from the feed and
from its commit's log record, before a fold and after it. A reader drops a
repeated event by its `source` and `id`.

A fold renumbers an idea's worklogs under the record they fold into. Every
event of that worklog, its creation included, then carries the new name as
its `subject`.

A worklog's span rows are events on the worklog alone, never on its record.
Every claim writes several spans, and a record's own changes already leave
them out. The array leaves out each row that changed no record or worklog.
So the `Slate-Feed-Cursor` header carries the `next` cursor. That cursor moves
past every row read, events or not. The default answer carries the header
too. The event is CloudEvents because fleet and its daemon read one envelope
from every service.

## A read answers where the feed stood before it, so a follower misses no write

`GET /records`, `GET /records/{number}`, `GET /worklogs` and
`GET /worklogs/{name}` each answer `Slate-Feed-Cursor`, under every media type.
A resource list carries the same cursor as `feed_cursor` beside `items`, so a
saved list holds its own place in the feed.

The handler reads the cursor before anything else, in the same transaction as
the read. Every row up to it committed before the read began, so the read
holds it. A row committed after that sorts after the cursor, so a follower
reads it from the feed. When a row commits between the two reads, it lands in
both. The follower then sees a change that it already holds. That repeat is
the price of never missing one.

- *Rejected:* reading the cursor after the handler's reads. When a row
  committed between the read and the cursor, it would sit behind the cursor
  and in no read.

## `slate show --follow` prints the read, then each event on what it names

```bash
slate show 4048 --follow                     # or slate/records/4048
slate show slate/worklogs/4941.3 --follow
slate show slate/records --follow --json     # the list, then one CloudEvent a line
slate show slate/records --since 3.81234.5501            # the events after it, then exits
slate show slate/records --since 3.81234.5501 --follow   # resumes there
```

The CLI reads the feed from the read's `Slate-Feed-Cursor` and keeps each
event whose `subject` is the one record, or sits under the collection. A
retired number names the record that it leads to, so the follow takes the
name that its read answered. Once caught up, it waits `feedPollInterval`
between polls. A human line reads:

```text
14:02:11 EST  slate/records/4048  issues update  status: open → in-progress  chris by hand  flow 3f2a9c1e
```

A 410 `feed_restored` reads the subject again and prints one line, then goes
on from the cursor that read answered:

```text
08:52:03 EST  feed restored on slate; read slate/records again (212 rows), following from 4.0.98812
```

With `--json` the read again prints as one JSON line instead. When a feed read
gets no answer, the CLI retries it under `cli-design.md`'s retry rule, bounded
by `feedReadAttempts`. It then exits 4 and names the cursor to resume at. An
interrupt prints that cursor too, then exits 130. So a script that bounds
`--since` with `timeout` tells a cut-off read from a whole one.

## Each committed write exports `slate.resource_changed` to the OTLP collector

Where `SLATE_EXPORT_RESOURCE_CHANGED_LOGS` is `true`, slate emits one OpenTelemetry
log record after each commit for each event that the feed would serve for its
rows. The event name and `fleet.kind` are `slate.resource_changed`, and the
body is the `RecordChange` JSON. The attributes are the CloudEvents semantic
convention's `cloudevents.*`, `fleet.kind` and `fleet.schema_version`. Each
shared identifier that the row carries is added too: the flow, the record or
worklog, the agent session and the actor. Each takes the name that its
`x-otel-attribute` gives it. Where the row holds a `job_run_id`, the record
carries it whole as `slate.job_run.id`. Where an upkeep pass made the write,
`slate.upkeep.pass` carries the pass id, so a warehouse query attributes each
write to its pass. `log_record_attributes` in
`tracing/resource_changed_log_records.py` builds the set. A rolled-back write
emits nothing. The listeners sit in that module, so no write path calls them.

The export is off by default. A collector stores a kind that it routes nowhere
in its general log table, with full-text indexes and no masking. Each body
holds a row's old and new values, record text included. So a deployment turns
the export on once its collector routes the kind to a table of its own.

## `POST /changes/export` sends a dropped event again, built by the same code

An export that fails after its commit is lost, while the trail keeps the
change. A reader that finds an event missing downstream, such as fleet's
warehouse gap fill, hands its id to `POST /changes/export`, or runs
`slate changes export <event id>...`. slate reads the trail rows that the ids
name in the feed's current epoch and builds each record with
`emit_resource_changes`, the function that the commit's export calls. So a
re-sent record carries the attributes, body and trace that a live one does,
and only slate writes that shape. Each record takes its trace from the trail
row's `traceparent`, the request that wrote the row.

```text
a gap fill
  slate show slate/records --since <cursor> --json   → events
  ids the warehouse lacks                             → missing
  slate changes export <missing...> --json            → {"sent", "unknown"}
```

- **The route answers once the collector took every record.** It hands them to
  the OTLP exporter directly and reads its answer. In opentelemetry-sdk 1.45,
  `BatchProcessor.force_flush` answers true whether or not the exporter
  succeeded. A refusal answers 502, so the reader keeps its cursor and asks
  again.
- **The route releases its database connection before it calls the
  collector.** The exporter gives up after `RESEND_EXPORT_SECONDS`, retries
  included, and the route answers 502. So a collector that is down holds a
  worker thread for that long and holds no pooled connection.
- **A re-sent record's instrumentation scope is `slate.changes.export`.** The
  commit's export emits under `slate.resource_changed`. The attributes, body,
  trace and `service.name` match. So a store keeps a re-send apart only where
  it keeps the record's instrumentation scope.
- **An id that names no event of the current epoch is answered under
  `unknown`.** A restore opens a new epoch, so an older id names nothing.
- **It answers 409 where `SLATE_EXPORT_RESOURCE_CHANGED_LOGS` is not `true`, or no
  OTLP endpoint is set**, because nothing would leave.
- **One request names at most one feed page of ids**, `FEED_PAGE` in
  `schemas/change_feed.py`. A longer list answers 422. `slate changes export`
  sends a longer list as several requests and prints their answers as one.
  `TestChangesExportRequestMaxIsTheAPIsCap` holds its cap level with the
  published `maxItems`.
- **It writes nothing in slate.** A re-sent record carries the commit's
  CloudEvents id, so a store keyed on source and id holds it once.
- **The scope `slate.changes.export` reaches it alone.**

*Option rejected:* fleet building the record itself from the feed's event.
Nothing compared fleet's copy of the attributes with slate's. When slate adds
an identifier or a schema version, the filled rows would keep the old shape.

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
