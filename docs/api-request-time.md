# Where the API's request time goes

Most of a request's time is spent in Python rather than in Postgres. Most of the API's database calls
came from one route, the worklog list. It ran one query per listed claim.

## Each database call is joined to its request by its parent span, never by its trace

slate's CLI forwards its caller's trace, as [tracing.md](tracing.md) says. So one trace can hold every
request that a Claude session sent. Summing database calls by `TraceId` adds up a whole session's
requests and overstates each one. Each database span's `ParentSpanId` is its request's server span, so
that pair is the join.

```bash
fleet warehouse query "
WITH s AS (SELECT TraceId, SpanId, SpanName AS route, Duration AS server_ns FROM otel.otel_traces
           WHERE Timestamp > now() - INTERVAL 7 DAY AND ServiceName = 'slate' AND SpanKind = 'Server'
             AND SpanName NOT LIKE '%/ready' AND SpanName NOT LIKE '%/health%'),
     c AS (SELECT TraceId, ParentSpanId AS SpanId, count() AS db_calls, sum(Duration) AS db_ns
           FROM otel.otel_traces
           WHERE Timestamp > now() - INTERVAL 7 DAY AND ServiceName = 'slate' AND SpanKind = 'Client'
           GROUP BY TraceId, ParentSpanId)
SELECT route, count() AS requests, quantile(0.5)(db_calls) AS calls_p50, sum(db_calls) AS calls_total,
       round(quantile(0.5)(db_ns / server_ns), 2) AS db_share_p50,
       round(quantile(0.5)(server_ns - db_ns) / 1e6, 1) AS non_db_ms_p50
FROM s INNER JOIN c USING (TraceId, SpanId) GROUP BY route ORDER BY calls_total DESC"
```

`Duration` is in nanoseconds, as the OpenTelemetry ClickHouse exporter writes it. `db.query.text` on
each database span holds its SQL, so grouping one request's spans by it shows a query that repeats.

## The database takes about a third of a request's time

Across every route but `/ready` and the health checks:

- **A median request makes about 27 database calls.**
- **The database takes about a third of a median request's time.**
- **The time outside the database** is about 150 ms at the median and about 650 ms at the 95th
  percentile. That is Python building ORM rows and serializing them.

## The worklog list ran one query per claim, because a default eager load stops at a cycle

`GET /worklogs?state=all` answers every worklog with its claim. The claim's view, `claim_view`, names
the claim's worklog through `claim.worklog`. `Claim.worklog` is declared `lazy='selectin'`, so it
reads as batched. It was not.

```python
# src/slate/services/worklog_views.py
WORKLOG_LOAD_OPTIONS = (
    selectinload(models.Worklog.claim).selectinload(models.Claim.worklog),
)
```

SQLAlchemy runs a relationship's default eager load only where its path has not already passed
through the target's mapper. That check stops an eager load from cycling forever. The path here runs
Worklog → claim → worklog, so the default load of `Claim.worklog` was skipped. Each read of it then
fell back to the lazy loader, one `SELECT … WHERE :param = worklogs.claim_id` per claim. An explicit
loader option on the path is exempt from that check, so naming the hop batches it into one `IN` query.

- **Before the fix**, a list of every worklog ran about 2,150 such queries. One reader sends that list
  about every two minutes, so the route made about two thirds of the API's database calls.
- **After it**, the list runs the same number of statements however many worklogs it answers.
- **The same trap waits on any default eager load whose path returns to a mapper it passed.** Name the
  hop in the query's options. Then run the list at two sizes, and check that its statement count holds.

## A Go server would cut the Python time and the resident memory, and leave the query design

The fleet's other services give the comparison:

- **projects' Go API** holds about 15 MiB. slate's API holds about 300 MiB at the median and peaks near
  its 512 MiB limit, under the allocator settings in [api-memory.md](api-memory.md).
- **fleet's daemon is Go and holds about 900 MiB**, because of what it keeps in memory. So the language
  sets the floor, and what a service caches sets the rest.
- **Go services that read Postgres through pgx answer in about 2 ms at the median**, as meso and nomad
  do. slate's median request takes over 200 ms.

A port would leave the query design as it is. One query per row costs the same round trips in either
language. A port would also let slate import the fleet's Go resource module rather than generate its
Python types from byte copies, and let the API's spec and the CLI share one module.

`gold.k3s_container_minutes` holds each container's memory by minute:

```bash
fleet warehouse query "
SELECT namespace, container, round(quantile(0.5)(memory_working_set_bytes) / 1048576) AS p50_mib,
       round(max(memory_working_set_bytes) / 1048576) AS max_mib
FROM gold.k3s_container_minutes WHERE minute > now() - INTERVAL 7 DAY
GROUP BY namespace, container ORDER BY p50_mib DESC"
```
