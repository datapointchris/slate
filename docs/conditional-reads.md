# Conditional reads

slate answers a GET with 304 Not Modified when nothing that its route reads has
moved since the tag the caller sends back. That is RFC 9110's conditional
request, the `ETag` and `If-None-Match` pair that GitHub's REST API serves.
A read that does miss composes once per version. Every reader that misses at
the same version boards that one composition and takes its bytes. Varnish calls
this request coalescing, and Go's `singleflight` does the same for a function
call.

```text
GET + If-None-Match ──▶ answer_unchanged_reads ──tag holds──▶ 304, no body
                              │ memo holds this version ──▶ held 200
                              │ a composition is aboard ──▶ wait, then its bytes
                              ▼ leads
                          handler ──200──▶ ConditionalReadAnswers ──▶ ETag, held in ANSWER_MEMO
```

`api/conditional_reads.py` builds the tag and answers without composing.
`api/read_declarations.py` holds what each route declares. `api/answer_memo.py`
holds the answers.

## A tag hashes the request's inputs, then counts the trail

Each 200 on a tagged route carries a weak tag and `Cache-Control: private,
no-cache`:

```text
W/"<prefix>.<watermark>.<rows>"          a route that the trail mark versions
W/"<prefix>.<watermark>.<rows>.<spend>"  a route that reads spend as well
```

The prefix hashes everything that picks the answer apart from the rows:

- the release, and when the process started, since a restart may change a setting
- the database, and when its server started
- the path, the sorted query, `Accept` and `Slate-Follow-Redirects`
- the fields selected, in their canonical order, or the whole answer where the
  request names no `fields` or asks for plain JSON
- the caller's scopes, or `person`
- a reading of each clock that the route declares

The marks follow the prefix. `trail_marks.mark_trail` reads the watermark, which
is the oldest transaction still running. It counts the trail rows at or above
it. `services/trail_marks.py` says why an equal count means that nothing
committed. A route reading spend adds
`mark_table(session, 'agent_sessions')`, which counts that table's own trail
rows. `mark_trail` leaves those rows out, because a score takes spend up to
`HELD_FOR` late. A spend route answers spend exactly, so it counts them.

A check stops counting at one row past the tag's own count. So an old tag costs
no more to check than a fresh one. A tag answers a plain 200 in any of these
cases:

- its watermark lies ahead of the current one
- its watermark lies more than `MOST_TRANSACTIONS_BEHIND` (200,000) transactions
  behind. Production ran 174,627 transaction ids in the 24 hours to
  2026-12-28 19:32 EST, read from the change feed's cursors. So a tag about a day
  old is still checked.
- it does not parse, or it is past the first four that `If-None-Match` names

## The version reads before the answer, each in one REPEATABLE READ snapshot

`callers.request_session` puts a GET on a tagged route at REPEATABLE READ. It
sets the level on the session's engine and opens no connection. The first
statement opens one, after the token is verified.

`conditional_reads.read_the_version` reads the version, decides the 304 or the
held answer, and ends its transaction. A miss then waits for a worker thread,
or for the composition it boards, holding no pooled connection. The handler
composes in a transaction of its own, whose one snapshot holds every commit the
version read saw. So the answer sits at the tag's version or after it.

A commit between the two lands in the answer and not in the tag. The next read
with that tag counts the commit and answers 200. That 200 was not needed, but a
stale 304 cannot happen. Holding the version's transaction open into the handler
instead kept a connection checked out while the request held no thread. A burst
of about 55 reads then left every thread waiting on the pool, and the API
answered 500s for 30 s.

Every other request keeps READ COMMITTED: each write, and each GET on an
untagged route. A write at REPEATABLE READ fails with SQLSTATE 40001 where
another transaction changed its row, and READ COMMITTED waits and goes through.

`change_feed.current_epoch` opens a restore's epoch in a READ COMMITTED session
of its own. Its read under the epoch lock then sees the epoch that the lock's
last holder committed, which a snapshot older than the lock would miss.

A read answers 200 untagged in two cases:

- **Its transaction has written.** Its counts hold its own uncommitted rows.
- **Its version fails to read.** The API logs `read_version_failed` and
  composes the answer.

## Each route declares the uncounted tables and clocks that its answer reads

The trail mark counts every audited write. A few tables write no trail row, or
write rows that `mark_trail` leaves out. A route names each such table that its
answer reads in `@versioned(reads=...)`. `UNCOUNTED_WRITES` says which part of
the tag a write to it moves:

| Table | Moves | Why |
| --- | --- | --- |
| `agent_sessions` | spend | the spend mark counts this table's own trail rows |
| `cost_amounts`, `cost_moments` | spend | a report writes them beside its session's audited `usage_reported_ts` |
| `span_hour_amounts` | spend | its triggers write it beside `cost_moments` and `cost_amounts` |
| `audit_trail` | trail | each of its rows is an audited write |
| `record_estimates`, `record_estimate_kinds` | trail | each is written beside an audited write |
| `feed_epochs` | database | an epoch opens only on a restored database, whose server started anew |
| `audit_trail_tables` | release | only a migration writes it, and a migration ships in a release |
| `upkeep_findings` | nothing | a finding is written with no audited row beside it |
| `upkeep_passes.lease_until_ts` | nothing | a renewal moves the lease with no audited row beside it |

A clock moves an answer with no write. A route names each clock that it reads
in `@versioned(clocks=...)`:

| Clock | Reading | Read by |
| --- | --- | --- |
| `day` | the calendar day in the request's `timezone` | anything that dates work, defers it, or sums by day |
| `held_for` | the score's hold window, one `HELD_FOR` epoch | every read that takes a score |
| `ends` | the earliest unended claim's expiry still ahead | anything that says whether a claim or worklog still holds |

A route whose answer reads a table that no part of a tag follows answers whole
and untagged, through `@answers_untagged(because=...)`. `versioned` refuses
such a table at import.

| Route | Reads | Clocks |
| --- | --- | --- |
| `/records` | trail, epochs, estimates | `day`, `ends` |
| `/initiatives/{id}` | trail, estimates | every clock |
| `/ideas/{id}`, `/checks/due` | estimates | every clock |
| `/ideas`, `/initiatives`, `/initiatives/board`, `/queue/board`, `/repos/board` | nothing uncounted | every clock |
| `/records/placed-scores` | trail | `day` |
| `/records/{number}/changes` | trail | none |
| `/claims` | trail | `ends` |
| `/worklogs`, `/worklogs/{name}` | trail, epochs, `span_hour_amounts` | `ends` |
| `/worklogs/current` | `span_hour_amounts` | `ends` |
| `/focus`, `/focus/usage` | `cost_*`, `span_hour_amounts` | `day` |
| `/focus/history` | nothing uncounted | `day` |
| `/forecasts` | `span_hour_amounts` | `day`, `held_for` |
| `/initiatives/{id}/steps`, `/issues/{id}/steps` | `span_hour_amounts` | none |
| `/sessions/{id}` | `agent_sessions`, `cost_*` | `ends` |
| `/totals` | `cost_*` | none |
| `/weights` | `cost_amounts` | none |
| `/artifacts`, `/artifacts/{record}/{name}`, `/comments`, `/documents`, `/documents/{record}/{name}`, `/labels`, `/labels/{slug}`, `/tags`, `/tags/{name}`, `/pursuits`, `/pursuits/{ref}/roadmap`, `/initiatives/board/text`, `/initiatives/shared-paths`, `/records/{number}/checks`, `/vocabulary`, `/weights/history` | nothing uncounted | none |

These routes answer untagged:

- **`/changes`** answers from a cursor. It reads every trail row, those of
  `agent_sessions` among them.
- **`/issues/ready`** answers 410 Gone, naming the route that replaced it.
- **`/artifacts/{record}/{name}/versions/{version}/content`** tags its own
  answer with the version's `content_digest`, a strong tag, and answers 304
  where `If-None-Match` names it. A version's bytes never change, so the digest
  holds for good, where a trail mark would move on every unrelated write.
- **`/upkeep/pending`, `/upkeep/passes`, `/upkeep/passes/{pass_id}` and its
  `brief`** answer findings or a lease, which leave no trail row.
- **`/records/batch`** declares `SELDOM_UNCHANGED`. It reads several records,
  so a write to any of them, a minute or a claim that ends moves its version.
  The replay below found such a version rarely held for one record.
- **`/records/{number}`, `/issues`, `/issues/{id}`, `/queue`, `/pursuits/{ref}`
  and `/initiatives/progress`** declare `SELDOM_UNCHANGED`. Every audited write,
  each minute and each claim that ends move their versions. The replay of
  2026-12-28 00:00–01:00 EST, run at the branch before they were untagged, found
  their tags rarely still held. Each miss paid for the version read and still
  composed:

  | Route | Reads | Answered 304 | Server time, main → tagged |
  | --- | --- | --- | --- |
  | `/records/{number}` | 3,082 | 45 | 1,186 s → 1,491 s |
  | `/initiatives/progress` | 128 | 1 | 69 s → 100 s |
  | `/issues` | 416 | 26 | 150 s → 164 s |
  | `/queue` | 63 | 1 | 45 s → 53 s |
  | `/issues/{id}` | 30 | 0 | 10 s → 14 s |
  | `/pursuits/{ref}` | 137 | 0 | 8 s → 10 s |

  The board's 451 reads, beside them, answered 221 with 304, and it fell from
  316 s to 199 s.

`tests/api/test_conditional_reads.py` holds the declarations true in four ways:

- **Every GET route declares.** `READ_DECLARATIONS` holds each handler, and
  `tests/api/get_route_reads.py` holds a read of each.
- **Each read sends only what its route declares.** The test seeds every kind of
  row, sends each read under each media type, and captures its SQL. A statement
  naming an undeclared table fails it. So does a score read without `held_for`.
- **A decision table answers each change.** It holds a row for each table above,
  each clock, and a forged, a too-old and an unparsable tag. Each row reads a
  route of every class and expects 304 or 200.
- **No body moves without its tag.** Each tagged route is composed at frozen
  instants with no write between: 30 seconds apart, 3 minutes, a day, and
  either side of a claim's expiry. Wherever two bodies differ, their tags must.

A new GET route takes a declaration, or the first test fails.

## A miss boards one composition per version

`ANSWER_MEMO` holds one answer per prefix, with the marks that it was composed
at. A read whose marks show nothing committed since takes the held bytes. A read
that misses boards the composition at its version. Its leader runs the handler.
`ConditionalReadAnswers` tags the leader's 200, holds its bytes, and hands them
to each reader aboard. A reader aboard waits on a future of its own event loop.
It holds no worker thread, and it gives its place in `connection_admission` up
while it waits. So a crowd of waiting readers never starves the composition, or
fills the gate that `docs/connection-admission.md` describes. Where the leader
fails, or waits past `BOARDED_FOR_SECONDS` (60), each reader composes its own.

The memo is one bounded pool for every client:

- **It admits an answer up to 2 MiB encoded.** The request log's
  `response_bytes` over 2026-12-28 EST put `/initiatives/board` at 880,710
  bytes at the median and 1,174,287 at most. It put `/issues` at 1,604,140 and
  4,041,336. A larger answer keeps only its headers, which a 304 carries. The
  leader still hands its whole body to each reader aboard.
- **It holds 22,123,520 bytes in all, and the answer served longest ago leaves
  first.** That is a quarter of the API pod's headroom under its 512 MiB limit.
  The pod's `container_memory_usage_bytes` peaked at 448,376,832 bytes in the
  week from 2026-12-22 00:00 EST, at 2026-12-27 02:29:57 EST. That left
  88,494,080 bytes. This query read it:

```sql
SELECT MetricName, max(Value) AS peak_bytes,
       argMax(ResourceAttributes['k8s.pod.name'], Value) AS pod,
       argMax(TimeUnix, Value) AS at
FROM otel.otel_metrics_gauge
WHERE MetricName IN ('container_memory_usage_bytes', 'container_spec_memory_limit_bytes')
  AND ResourceAttributes['k8s.pod.name'] LIKE 'slate-api%'
  AND TimeUnix >= '2026-12-22 05:00:00' AND TimeUnix < '2026-12-29 05:00:00'
GROUP BY MetricName
```

## A 304 carries each header that its 200 carries beside the body

The memo keeps each header of the leader's 200 but those of its one request or
its transport: `Content-Length`, `Content-Type`, `Date`, `Server` and
`X-Request-ID`. A 304 and a held 200 carry those kept headers. Each also
carries the current tag and `Cache-Control`. Where the route's 200 declares
`Slate-Feed-Cursor`, each reads the cursor again, because it moves with every
trail row. The memo sits inside the request log's middleware, so a held answer
never carries another request's id.

A held answer keeps the moment that it was composed at:

- `read_ts` on each board
- `generated_ts` on a forecast
- `window.until` on the focus's standing and usage
- the last point of an initiative's burn-up

Each moves only where the route's tag does. A held body's `feed_cursor` may lag
the header's. A reader that follows the older cursor reads again the changes
that it already holds.

A scored answer may be one `HELD_FOR` epoch older than its score. A score
already serves a derivation for up to `HELD_FOR`, and the tag's `held_for`
reading moves once each epoch.

## One function narrows the clocks and the spend mark to a selection

`read_declarations.version_inputs(declared, needed)` names the clocks and marks
that a read depends on. `needed` is the set of derivations that the request's
`fields` select, from `api/field_selection.py`. A request with no `fields`, or
one that asks for plain JSON, needs every derivation. So it reads every declared
clock, and the spend mark where the route reads spend.

A selection narrows the tag in two places:

- **`held_for` drops where no score is selected.** The score's hold window moves
  nothing else in the answer.
- **The spend mark drops where no spend is selected.** Three reads answer 304
  across a write to `agent_sessions` alone:
  - `/totals` selecting only `scope`, `worklog_count` and `link_counts`
  - `/focus` selecting only `focus`, `unit` and `window`
  - a worklog read selecting neither `status.amounts` nor `status.spans`

`day` and `ends` stay. A claim's expiry moves the state, the conditions and the
claim, which most selections hold. A list route composes every derivation,
because its order and filters read scores and readiness, so `fields` cuts its
bytes and leaves its tag whole.

## A replay sends a recorded hour at a local slate, at its recorded spacing

`tools/replay-a-day-of-slate-traffic` replays production's hour from 2026-12-28
00:00 to 01:00 EST. That hour held 7,627 requests. Run it from the repo root,
through uv:

```bash
uv run tools/replay-a-day-of-slate-traffic export --out ~/replay/traffic.json
uv run tools/replay-a-day-of-slate-traffic seed --scale 600
uv run tools/replay-a-day-of-slate-traffic serve --checkout <a slate checkout> --label before
uv run tools/replay-a-day-of-slate-traffic send --traffic ~/replay/traffic.json --from 0 --to 480
uv run tools/replay-a-day-of-slate-traffic send --traffic ~/replay/traffic.json --from 480 --to 960
# ... on to --to 3600
uv run tools/replay-a-day-of-slate-traffic burst --path /initiatives/board --concurrency 120
uv run tools/replay-a-day-of-slate-traffic stop
uv run tools/replay-a-day-of-slate-traffic report --label before --label after
uv run tools/replay-a-day-of-slate-traffic drop
```

Each verb does one step:

| Verb | What it does |
| --- | --- |
| `export` | reads the hour's server spans with `fleet warehouse query`, and each idea's, initiative's and pursuit's number from production through `slate auth token` |
| `seed` | starts a Postgres in Docker, migrates it as the owner, and writes `tests/test_data/synthetic_records.py` at `--scale` as the app. Scale 600 writes 10,800 issues |
| `serve` | builds the checkout's image, copies the seeded database, and starts that API beside a stand-in OIDC issuer. Each label starts from the same rows |
| `send` | sends each request from `--from` to `--to` seconds into the hour at its recorded offset, against the one server `serve` started |
| `burst` | sends `--concurrency` reads of `--path` at once, reads `/health` every 0.25 s until the last answers, and appends each status's count, the times and the pool's connections after to `bursts.jsonl` |
| `stop` | keeps the API's log, and removes the API and the issuer |
| `report` | sums each label's log: server seconds, the 304 share, how each tagged read was answered, and compositions per version |
| `drop` | removes every container, the network and each image that the tool made |

A chunk of 480 seconds ends inside ten minutes, because `send` waits at most
90 seconds for its last answers. The server runs across chunks, so its memo and
its process start hold for the whole hour.

The replay maps and rebuilds what production's spans cannot carry:

- **Each recorded number maps to a seeded record of its kind** by
  `seeded_record`, the number modulo how many of that kind the seed holds. A
  number is an issue unless the export found it among the ideas, initiatives
  or pursuits.
- **Each write is rebuilt from `REBUILT_WRITES`**, one body per route, since a
  span records no body. A write to a route with no entry is never sent.
- **Each caller holds what its own answers gave it**: a tag per read, a feed
  cursor and the next page of each list. A caller is the span's fleet session,
  else one anonymous caller.
- **A request the seed has no counterpart for is counted by its reason and
  never sent.** An upkeep pass by id is one. A next page that the caller never
  read the page before is another.

Every caller calls as a person through the CLI's client id. The spans record no
`Accept`, so each read asks for plain JSON.

## What was rejected

- **One slate-wide version from the trail mark alone.** It leaves spend and
  upkeep writes out of its count, so a route reading them would answer a stale
  304.
- **Spend held for the score's minute.** Spend is exact today, so a held minute
  would serve old spend after a report.
- **A version per record.** A record's answer derives from its blockers, its
  score and its initiative.
- **A tag over a hash of the body.** slate would still compose every answer to
  hash it.
