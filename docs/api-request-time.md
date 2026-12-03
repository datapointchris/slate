# Where the API's request time goes

Most of a request's time is spent in Python rather than in Postgres. Each request also makes dozens of
database calls. Both point at the same work: building and serializing many ORM rows per answer.

## The database takes about a third of a request's time

Each request's server span sits in a trace with one client span per database call. Comparing the two
over a week of traces gives:

- **About 40 database calls** in a median request, apart from `/ready` and the health checks.
- **The database's share of a request's time** is about a third at the median, and about two thirds at
  the 90th percentile.
- **The time outside the database** is about 160 ms at the median and about 700 ms at the 95th
  percentile.

Some traces hold more database time than their request's own span. The share above reads only the
requests whose database time fits inside the request.

```bash
fleet warehouse query "
WITH s AS (SELECT TraceId, Duration AS server_ns FROM otel.otel_traces
           WHERE Timestamp > now() - INTERVAL 7 DAY AND ServiceName = 'slate' AND SpanKind = 'Server'
             AND SpanName NOT LIKE '%/ready' AND SpanName NOT LIKE '%/health%'),
     c AS (SELECT TraceId, sum(Duration) AS db_ns, count() AS db_calls FROM otel.otel_traces
           WHERE Timestamp > now() - INTERVAL 7 DAY AND ServiceName = 'slate' AND SpanKind = 'Client'
           GROUP BY TraceId)
SELECT count() AS requests, quantile(0.5)(db_calls) AS db_calls_p50,
       round(quantile(0.5)(db_ns / server_ns), 2) AS db_share_p50,
       round(quantile(0.5)(server_ns - db_ns) / 1e6, 1) AS non_db_ms_p50,
       round(quantile(0.95)(server_ns - db_ns) / 1e6, 1) AS non_db_ms_p95
FROM s INNER JOIN c USING TraceId WHERE db_ns <= server_ns"
```

`Duration` is in nanoseconds, as the OpenTelemetry ClickHouse exporter writes it.

## A Go server would cut the Python time and the resident memory, and leave the database calls

The fleet's other services give the comparison:

- **projects' Go API** holds about 15 MiB. slate's API holds about 300 MiB at the median and peaks near
  its 512 MiB limit, under the allocator settings in [api-memory.md](api-memory.md).
- **fleet's daemon is Go and holds about 900 MiB**, because of what it keeps in memory. So the language
  sets the floor, and what a service caches sets the rest.
- **Go services that read Postgres answer in single milliseconds at the median**, as meso and nomad do.
  slate's median request is over 100 ms.

A port would leave the 40 calls a request makes. Batching those reads helps in either language, and is
the cheaper first step. A port would also let slate import the fleet's Go resource module rather than
generate its Python types from byte copies, and let the API's spec and the CLI share one module.

`gold.k3s_container_minutes` holds each container's memory by minute:

```bash
fleet warehouse query "
SELECT namespace, container, round(quantile(0.5)(memory_working_set_bytes) / 1048576) AS p50_mib,
       round(max(memory_working_set_bytes) / 1048576) AS max_mib
FROM gold.k3s_container_minutes WHERE minute > now() - INTERVAL 7 DAY
GROUP BY namespace, container ORDER BY p50_mib DESC"
```
