# The API's memory

The image sets two glibc tunables, `MALLOC_ARENA_MAX=2` and `MALLOC_MMAP_THRESHOLD_=131072`. Without
them the API's resident memory climbs in steps until the kernel kills it at its limit, though the
memory Python holds stays flat.

## glibc keeps what a request frees

The growth is freed memory that the allocator never hands back, not objects slate keeps.

- **Each request runs on a thread of its own.** A `def` handler runs on anyio's thread pool, which
  grows to 40 threads.
- **glibc gives threads their own arenas.** It allows up to eight per core, so 64 on an eight-core
  node.
- **An arena keeps what is freed in it.** Free space returns to the kernel only from an arena's
  top, so one live block above a freed region pins the region.
- **A large buffer lands in an arena after the first.** glibc maps a block of 128 KiB or more on
  its own and unmaps it on free. Each time it unmaps one, it raises that threshold to the block's
  size, up to 32 MiB. After the first multi-MiB list response, every later one is carved from an
  arena instead.

So resident memory becomes the sum of every arena's high-water mark. It rises each time a large
read lands on a thread whose arena has not yet held one that large, and it never falls. The largest
reads are `GET /issues?status=all`, `GET /initiatives/progress`, `GET /issues` and `GET /queue`.
Each answers several MiB of JSON and builds many times that in rows and models first.

**A view polling the queue reads `GET /queue/board`, not `GET /queue`.** The board answers the
same rows without their records. The readiness pass that both reads share sets the floor of what
it grows.

## Two arenas and a fixed mmap threshold hold it level

Each setting answers one half of the cause:

- **`MALLOC_ARENA_MAX=2`** makes threads share two arenas. Memory that one request frees is reused
  by the next, whatever thread it lands on.
- **`MALLOC_MMAP_THRESHOLD_=131072`** fixes the threshold at its default. Setting it turns off the
  dynamic raise, so every buffer of 128 KiB or more is mapped on its own and unmapped on free.

The two were chosen by replaying production's GET mix, weighted by a day of its request log, from
six clients at once against the release image under a 512 MiB cgroup limit:

| Allocator | Resident memory |
| --- | --- |
| glibc defaults | killed at 512 MiB after about 200 requests |
| `MALLOC_ARENA_MAX=2` alone | still climbing, 312 to 430 MiB, after 790 |
| both settings | level at 333 to 349 MiB from the first minute |
| jemalloc through `LD_PRELOAD` | level at 330 to 350 MiB, with one spike to 402 |

Those four shared one Postgres. The release image alone, under the same six clients, served about
2,500 requests in twelve minutes, roughly ten times production's average rate. It leveled at 385 to
395 MiB from the fourth minute, with a peak of 405. The level rises with how many large reads overlap,
because each one's rows and models are live until its response is sent.

*Rejected:* jemalloc. It levels off no lower, and needs a package in the image and a preload.

*Rejected:* a larger limit. The growth has no ceiling below the sum of 40 threads' peaks, so a
larger limit only moves the kill later.

*Rejected:* calling `malloc_trim` on a timer. It returns free pages, but leaves the arenas that
caused them in place.

## The resource answer levels within 20 MiB of the default

Under `application/vnd.fleet.resource+json`, each list item is built as its resource and written
straight to bytes. The bytes collect in 256 KiB chunks. All of them are written before the handler
returns, so the default answer's rows and models are freed before a slow reader is sent the body.
`docs/records.md` gives the answer's shape.

One read of the largest lists shows what each step saved, by its peak Python allocation:

| Read | Default | Resource list built whole | Each item through `to_json` | Chunked |
| --- | --- | --- | --- | --- |
| `GET /issues?status=all` | 113.3 MiB | 234.6 MiB | 144.4 MiB | 113.7 MiB |
| `GET /queue` | 88.1 MiB | 153.2 MiB | 100.5 MiB | 95.0 MiB |

The replay used `tests/test_data/synthetic_records.py` at scale 600. That seeds 10,200 issues,
1,800 initiatives, 1,200 ideas and 600 pursuits. The mix gave each route its day's total from the
request log, shared among its ten most frequent queries. Six clients read for five minutes.

**At that scale, 512 MiB is too little for either shape.** The default answer was killed 107
seconds into the mix. The replay in the section above ran on production's own records and leveled
at 385 to 395 MiB. So the shapes were compared under a 2 GiB limit. No run reached it, and the two
shapes level in one band:

| Answer | Requests | Anon after the first minute | Peak |
| --- | --- | --- | --- |
| `application/json` | 401 | 354–564 MiB | 617 MiB |
| resource | 360 | 366–583 MiB | 639 MiB |

The resource's band sits 12 to 19 MiB above the default's. Those MiB decide the kill when a limit
sits just above the default's level. On a mix weighted toward `GET /issues?status=all`, the
default lasted seven minutes at 512 MiB. The resource was killed within six.

Each list body grows by about a third under the resource, by its largest answer in the replay:

| Read | Default | Resource |
| --- | --- | --- |
| `GET /issues` | 12.1 MB | 16.0 MB |
| `GET /queue` | 10.7 MB | 13.7 MB |
| `GET /initiatives` | 1.13 MB | 1.56 MB |
| `GET /ideas` | 0.88 MB | 1.27 MB |
| `GET /worklogs` | 434 KB | 567 KB |
| `GET /pursuits` | 277 KB | 370 KB |

*Rejected:* building the list of resources and serializing it whole. Its peak doubled the default's,
because the rows, the resources and the joined body were live at once.

## A page loads only its own rows whole

A list route sorts and filters light keys for every matching row, and loads only the page's rows
whole. `docs/records.md` gives the page's contract. Cutting the page after loading every row would
leave most of the peak in place. One read of `GET /issues?status=all` shows each part, by its peak
Python allocation:

| Read | Peak | Body |
| --- | --- | --- |
| whole, default answer | 100.6 MiB | 26.7 MB |
| whole, resource | 125.7 MiB | 28.8 MB |
| `limit=500`, light keys first, as the route reads it, either answer | 35.2 MiB | 2.6–2.8 MB |
| `limit=500`, cut after loading every row whole, either answer | 64.7 MiB | 2.6–2.8 MB |
| every issue loaded whole, alone | 45.4 MiB | — |
| the light columns of every issue | 1.9 MiB | — |
| 500 issues loaded whole by id | 5.2 MiB | — |

A page still pays for the readiness pass and the scores. Every read of a list measures both whole.
The page's own views make up the rest.

`tracemalloc` measured it on 2026-12-12, in a pytest process against the test Postgres. The
database held `tests/test_data/synthetic_records.py` at scale 300, 5,100 issues. Each description
was set to 3,850 bytes, the size of production's on 2026-12-01. Production then held 4,750 issues,
and its whole read answered 27.6 MB.

## A walk pays the order's pass once per page

Every page measures readiness and scores every issue again, because the token
holds no order. `GET /queue` also places every queue row on each page. So a walk
of a whole list costs about one pass per page:

| Read | Whole | 500-row walk |
| --- | --- | --- |
| `GET /issues?status=all` | 2.69 s | 11 pages, 10.50 s |
| `GET /issues` | 2.33 s | 9 pages, 8.65 s |
| `GET /queue` | 2.12 s | 6 pages, 10.42 s |
| `GET /initiatives?status=all` | 0.86 s | 2 pages, 1.45 s |
| `GET /worklogs?state=all` | 0.14 s | 1 page, 0.07 s |

One `GET /issues?status=all&limit=1` took 0.88 s, the pass alone. The page
count grows with the list, so a walk's time grows with the square of it.
`time.perf_counter` measured each read on 2026-12-12, in a pytest process over
the same 5,100 synthetic issues as the table above. 4,500 of them were unclosed.

Holding a walk's order between its pages would cost memory instead. One pass
kept 3.1 MiB of readiness and 16.4 MiB of scores, by `tracemalloc` over the same
issues. Each walk in flight would hold both until it ended or expired. slate-api
used 0.05 to 0.10 cores a day from 2026-12-10 to 2026-12-13, with no CPU limit,
by `gold.k3s_container_minutes`. The same table shows its working set reaching
445 MiB on 2026-12-08, against a 512 MiB limit. So the route spends CPU again on each page, and holds no order.

## Reading it again

The request line carries `query` and `response_bytes`, so a step in the memory curve can be matched
to the reads that preceded it. Inside the process, glibc's `mallinfo2()` tells the two causes
apart. Its `uordblks` is memory in use and `fordblks` is memory freed and held. A climbing
`fordblks` under a flat `uordblks` is the allocator. Both climbing is something slate holds.
