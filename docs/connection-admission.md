# Connection admission

slate admits only as many API requests at once as its database pool holds
connections. The rest wait on the event loop, holding no worker thread and no
connection. A request that waits too long answers 503 with `Retry-After`,
never 500. This is a bulkhead: a concurrency limit with a bounded queue in
front of a scarce resource, as Netflix's `concurrency-limits` and Envoy's
admission control put one in front of a service.

```text
request ──▶ RequestLoggingMiddleware ──▶ ConnectionAdmission ──place free──▶ ConditionalReadAnswers ──▶ route
                                              │ no place within the wait ──▶ 503 with Retry-After
/health, /ready ─────────────────────────────▶ (outside /api/v1, never held)
```

`api/connection_admission.py` holds the gate. `database/session.py` names the
pool's size, and `api/main.py` installs the gate with that many places.

## A request holds its connection while it waits for threads, so a larger pool wedges too

A request checks a connection out at its first statement and holds it until
its answer is sent. In that time it waits for worker threads more than once:

- FastAPI runs a sync handler on one of anyio's 40 threads.
- FastAPI validates a sync handler's answer on another thread
  (`fastapi/routing.py`, `serialize_response`), while the session's
  transaction is still open.
- `record_scores.ScoresMemo.scores` reads the trail on the request's session,
  then waits on a derivation that another request leads.

When more requests are in flight than the pool has connections, every thread
can end up waiting on the pool while every connection waits on a thread. Each
checkout then fails at the pool's 30 s timeout with `QueuePool limit of size
5 overflow 10 reached`, and its request answers 500. `/health` is a sync
handler too, so it waits behind them for a thread. This is hold and wait
between two pools of different sizes, the pool-locking deadlock that
HikariCP's pool-sizing page describes.

Sizing the pool to the threads does not remove it. A request still holds a
connection while it waits for a thread, so 40 connections wedge the same way
under a burst past 80 requests. The bursts below measured that.

## The gate admits 15 requests, the pool's 5 connections and 10 of overflow

`ConnectionAdmission` admits a request under `/api/v1` only while fewer than
`POOL_CONNECTIONS` are admitted. An admitted request's checkout waits only on
a connection that another admitted request is using. The 40 threads
outnumber the 15 admitted requests, so a connection holder never waits long
for a thread. Neither pool waits on the other.

- **A request that waits `ADMISSION_WAIT_SECONDS` answers 503** with
  `Retry-After` and the API's error body, both from `api/error_answers.py`.
  The CLI sends a read up to `requestAttempts` times within
  `apiRequestTimeout`, and pauses for what `Retry-After` names between tries.
  The wait is sized so that every try and pause fits inside that timeout.
  So a read refused on every try still shows the gate's message rather than
  a client timeout. `tests/api/test_connection_admission.py` reads both CLI
  constants and fails a wait that stops fitting.
- **`/health` and `/ready` sit outside `/api/v1`, so the gate never holds a
  probe.**
- **A request that waits on something holding no connection gives its place
  up.** `place_given_up` releases the place and takes one back after, raising
  `NoPlaceFree` where none comes within the wait. A reader aboard another
  request's composition does this, so a crowd of readers waiting on one
  composition never fills the gate.
- **A checkout that still waits past the pool's timeout answers 503** with
  `Retry-After`, logged as `api_pool_exhausted`.
- **Each request line carries `admission_wait_ms`**, the milliseconds it
  waited for places. A refused request's wait counts, and so does a reader's
  wait to take its place back.

## A reader aboard takes the leader's answer whatever its size

`ANSWER_MEMO` admits an answer up to 2 MiB, and holds only the headers of a
larger one. Where readers are aboard, the leader keeps a larger body until it
is sent, and each reader takes those bytes. Where no reader waits, the leader
stops keeping a body once it passes the admission, so a slow client never
pins a streamed list. A reader that found no body would compose its own
copy. The seeded board is 2,822,179 bytes, so 120 such readers would run 120
compositions on one GIL. `docs/conditional-reads.md` has the memo's bounds.

## What bounds the pool is the cluster's 100 connections, shared by every app

The pool keeps 5 connections and opens up to 10 more, SQLAlchemy's defaults:

- **Cluster `postgres` serves every app on the k3s cluster** from one
  instance, `postgres-1`. Its `max_connections` is 100, which
  `otel.otel_logs` showed in the instance's `max_connections setting:` line
  on 2026-12-29 and 2026-12-30. Postgres keeps 3 of those for superusers.
- **slate runs one replica of one uvicorn process**, and a release surges a
  second pod beside it (`deploy/app/api.yaml`). So slate's pools hold at most
  30 connections during a rollout.
- **Each score derivation opens one connection outside the pool**, one zone
  at a time, and the migration Job opens one as the owner.

A pool sized to the 40 threads would hold 80 connections during a rollout,
four fifths of what every app shares. The gate needs no more connections than
the pool already holds.

## The bursts measured each fix

`uv run tools/replay-a-day-of-slate-traffic burst --path <path> --concurrency
120` sent each burst at a local slate seeded with `seed --scale 600`, on
2026-12-31. Each burst started on a newly served API, so its score memo was
cold. The burst also read `/health` every 0.25 s until the last read
answered. The table gives each status's count, the burst's wall time and the
slowest `/health` read.

The `debcce1` rows waited 10 s for a place, and the `ea37533` rows wait 6 s.
The `ea37533` rows ran later on a less loaded box. Its scale-600 seed wrote
the records in 9.0 s, against 70.1 s before the other rows. So compare their
statuses with the other rows, and their times only with each other.

120 concurrent reads of `/initiatives/board`, a 2,822,179-byte answer:

| Code served | 200 | 500 | 503 | Wall | Slowest `/health` |
| --- | --- | --- | --- | --- | --- |
| `5439996`, before either fix | 46 | 74 | 0 | 122.1 s | 44.85 s |
| `5439996` with a pool of 5 and 35 of overflow | 80 | 40 | 0 | 180.2 s | 120.12 s |
| the gate alone, with no place given up and no shared answer | 16 | 0 | 104 | 21.7 s | 3.35 s |
| `debcce1` without the gate | 120 | 0 | 0 | 9.3 s | 1.06 s |
| `debcce1` | 120 | 0 | 0 | 7.2 s | 0.26 s |
| `ea37533` | 120 | 0 | 0 | 1.6 s | 0.07 s |

120 concurrent reads of `/records?limit=1`:

| Code served | 200 | 500 | 503 | Wall | Slowest `/health` |
| --- | --- | --- | --- | --- | --- |
| `5439996`, before either fix | 120 | 0 | 0 | 3.6 s | 1.08 s |
| `5439996` with a pool of 5 and 35 of overflow | 120 | 0 | 0 | 2.4 s | 0.68 s |
| `debcce1` | 120 | 0 | 0 | 3.0 s | 0.18 s |
| `ea37533` | 120 | 0 | 0 | 1.3 s | 0.08 s |

120 concurrent reads of `/queue`, untagged, 3,906,338 bytes and about 6 s
alone. No memo shares it, so it shows the gate on its own:

| Code served | 200 | 500 | 503 | Wall | Slowest `/health` |
| --- | --- | --- | --- | --- | --- |
| `5439996`, before either fix | 30 | 90 | 0 | 219.1 s | 71.0 s |
| `debcce1` without the gate | 30 | 0 | 90 | 172.8 s | 33.91 s |
| `debcce1` | 15 | 0 | 105 | 61.0 s | 5.17 s |
| `ea37533` | 15 | 0 | 105 | 14.9 s | 0.97 s |

Every pool sat at 5 idle connections once its burst ended, and a read sent
after each answered 200. The 500s were each `QueuePool limit`, read from the
API's log. Without the gate, the `/queue` burst's 503s came from the pool
timeout. With it, they came from the gate. At `ea37533`, each of the 105
refused request lines logged an `admission_wait_ms` of 6,125 to 6,303.

## On a loaded box, fifteen heavy compositions slowed `/health` past 2 s

The `/queue` burst holds 15 CPU-bound compositions on one GIL. The event loop
then waits its turn for the GIL. On the loaded box, `/health` answered in up
to 5.17 s at `debcce1`, and an earlier run of the same code reached 12.2 s.
On the quieter box, its slowest read at `ea37533` took 0.97 s. The board and
record bursts stay under 0.3 s, because they run one composition or none.

## What was rejected

- **A pool sized to the worker threads.** It still answered 40 of 120 board
  reads with 500, and `/health` took up to 120.12 s. It would also hold 80 of
  the cluster's 100 connections during a rollout.
- **`/health` as an `async def`.** Under the `/queue` burst it answered in up
  to 10.69 s, against 12.2 s as a sync handler in the run beside it. The GIL,
  not the thread hop, held it.
- **A gate that counts a reader aboard.** In the board burst it answered 104
  of 120 reads with 503. Each reader aboard held a place while the leader
  composed, and then composed its own board. That run shared no large answer
  either, so it does not split the two causes.
