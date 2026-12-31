# Artifacts

A record of any kind keeps versioned artifacts: files of any type, such as a
screenshot or the sketch it was built to. `slate artifacts` is the CLI, and the
API serves them under `/api/v1/artifacts`. A document holds text that a person
or an agent reads and comments on line by line, as `documents-and-comments.md`
says. An artifact holds bytes that slate never reads.

## An artifact is named on its record, and each changed write adds a version

`412/sketch` is record 412's artifact named `sketch`, and `412/sketch@2` is its
second version. A name follows the same pattern as a document's name, and is
unique on its record.

`PUT /artifacts/{record}/{name}` takes the file as its raw body, under the
file's own `Content-Type`. The write that creates the artifact answers 201, and
each later one answers 200.

- A write whose bytes, type and `built_to` all match the newest version writes
  nothing, and warns `artifact_unchanged`. So repeating a write changes nothing.
- An empty body answers 422, as a blank document body does.
- A missing or malformed `Content-Type` answers 422. The type's essence is
  stored lowercased, as `image/svg+xml`, and its parameters are kept.
- The API computes each version's `content_digest`, as `sha256:<hex>`. A client
  never sends one.

The write names the agent session and host that wrote it in its `session` and
`host` query parameters. The version records that session's live worklog. A
session in no live worklog writes the version anyway, and the write warns
`no_worklog`.

`slate artifacts write <record> <name> --file <path>` sends the file. Where
`--content-type` is left out, the CLI takes the type from the file's extension,
and then from its first bytes.

## A version may name the version it was built to

`built_to=412/sketch@1` records that this version was built to match that one,
as a screenshot is built to a sketch. A `built_to` with no version names the
newest. One that names no artifact or no version answers 422.

The API stores the reference as the artifact's id and version. So the link
survives a fold that moves or renames the artifact it names, and a read answers
where that artifact lives now. A `built_to` naming an address that a fold
retired reads the artifact that moved.

The version also keeps the address that its write named, as text. A build's
source is a fact about the past, which outlives the source. So when the
source's record is deleted, the delete clears the id and version. The read then
answers the kept address, which no longer resolves. The delete's answer names
each version that lost its link as `artifact_unlinked`, on that version's own
record.

## The bytes live in Postgres beside the record, at most 8 MiB a version

Each version's bytes are a row of `artifact_contents`, beside its
`artifact_versions` row. The record's own backup then holds them. A fold moves
them, and deleting a record deletes them, in the same transaction as the
record's other rows.

- *Rejected:* an object store beside Postgres. It is a second store to back up
  and restore, and a write would span two stores with no transaction over both.

The bytes sit in a table of their own so that no list or version read loads
them. The audit trail records `artifact_versions` and not `artifact_contents`,
because a trail row holding megabytes would weigh down every change-feed read.
A content row is always written beside its audited version row. So the trail
marks that write, and no held score goes stale, as `trail_marks.py` says.

`ARTIFACT_MAX_BYTES` in `services/artifacts.py` caps a version at 8 MiB. A body
past it answers 413, with a detail that names the cap.

- A declared `Content-Length` past the cap answers 413 before any byte is read.
- A body streamed with no length is read until it passes the cap, then refused.

An `async` dependency reads the body, because Starlette reads a request's stream
only from the event loop. The handler stays `def`, as every handler that awaits
nothing is.

The release image stays inside a 512 MiB container limit under parallel
cap-sized load. This was measured on 2026-12-30, from the container's cgroup v2
`memory.peak`, with the image built from this repo's `Dockerfile` and run under
`--memory 512m --memory-swap 512m` beside Postgres 16:

| Load | Peak |
| --- | --- |
| idle | 143 to 152 MiB |
| one 8 MiB write | 159 to 164 MiB |
| 4 writers and 4 readers of 8 MiB bodies, 3 rounds | 323.2 MiB |
| 8 writers and 8 readers of 8 MiB bodies, 3 rounds | 426.4 MiB, slowest request 3.0 s, no OOM kill |
| a declared 512 MiB body | refused 413 in under 10 ms, peak up by 3.4 MiB at most |
| a 64 MiB body streamed with no length | refused 413 in 51 to 80 ms, peak up by 5 to 8 MiB |

## The content route answers untagged, with the version's digest as its tag

`GET /artifacts/{record}/{name}/versions/{version}/content` answers a version's
bytes under its stored type. No version changes after its write, so the route
answers with headers that let a client keep the bytes:

- `ETag` is the quoted `content_digest`. An `If-None-Match` that names it answers
  304 with no body.
- `Cache-Control: private, max-age=31536000, immutable, no-transform`. Under
  `no-transform`, an edge such as Cloudflare neither compresses the bytes nor
  rewrites an HTML file's email addresses. Compressing them would weaken the
  tag to `W/"sha256:…"`, and a rewrite would change the bytes that the digest
  names.
- `X-Content-Type-Options: nosniff` and `Content-Security-Policy: sandbox`. A
  stored HTML or SVG file then never runs script at the API's origin, even when
  a browser opens it.

The route is `@answers_untagged` in `conditional-reads.md`'s terms. The trail's
marks would tag every read again after any write anywhere, and the digest is an
exact tag of these bytes.

The CLI's answer store keeps none of these answers. Each is up to 8 MiB, and
`get` writes it to a file once, so a kept copy would only crowd out the small
reads that the store holds.

`slate artifacts get <record> <name> [--version <v>] --out <path|->` reads the
newest version where `--version` is left out. It checks the bytes' sha256
against the `ETag`, then replaces the file at `--out` through a temporary file
and a rename. So an interrupted read never leaves half a file.

## A record's read lists its artifacts, and a list reads one record or an initiative's issues too

- A record's read carries `status.artifacts`, and `slate show` prints them under
  `Artifacts (n):`.
- `GET /artifacts?record=<n>` lists one record's artifacts, each with its newest
  version, by name. `record` is required.
- `with_issues=true` adds the artifacts of an initiative's issues, after the
  initiative's own, by record and then name. Each row carries its `record`, so a
  client groups them with no read per record. On any record but an initiative
  it answers 422.
- `GET /artifacts/{record}/{name}` answers the artifact with every version,
  oldest first.

The three reads are in the `slate.records.read` scope. Only
`slate.claimed-record-artifacts.write` reaches the write, and only on a record
whose live claim the write's `session` holds, as [claims.md](claims.md) says.
No unclaimed scope reaches it, so only a person writes an artifact on any
record. No artifact read serves
the fleet's resource answer. An artifact is no record, and the fleet's
collection schema names no artifact collection.

## `open` sets each build beside the version it was built to, on one local page

The API answers only a bearer token, so a browser cannot fetch an artifact
itself. `slate artifacts open <record> [--with-issues]` downloads the files
with the CLI's own login, and hands the browser one local page.

- It lists each artifact's newest version, as `list` does. Where a `built_to`
  names a version that the list lacks, it reads that artifact, on any record.
- It keeps each version at
  `$XDG_CACHE_HOME/slate/artifacts/<record>/<name>/<version>.<ext>`, one
  download at a time, through the same checked read as `get`.
- A kept file whose sha256 is the version's `content_digest` sends no request,
  so a second run reads no bytes. Nothing in slate clears the cache.
- It writes `<record>/index.html` beside the files and prints its path. It then
  hands the page to `xdg-open`, or `open` on macOS. Where no browser starts,
  stderr says why, and the command still succeeds.
- On a record with no artifacts, it prints `No artifacts.` and writes nothing.

Each row sets one version on the left, and every newest version built to it on
the right, as a sketch with its screenshots.

- A version that nothing was built to reads `no screenshot names it yet`.
- A version older than its artifact's newest says which newer version exists.
- A source on a deleted record is known only by its kept address. Its row
  shows that address with no file, and says the source is gone.

An `image/*` type draws inline. A type that is neither an image nor HTML is a
link. `text/html` runs in an `<iframe sandbox="allow-scripts">`. The frame never gets
`allow-same-origin`, so a sketch's script cannot reach the page or the other
kept files. The page is drawn by Go's `html/template`, which escapes each value
for where it lands: a text node, an attribute or a URL.

## A fold carries a record's artifacts, and each old address still reads

Folding an idea or an initiative moves its artifacts to the target, as it moves
its documents. An artifact whose name the target already holds is renamed
`<name>-from-<folded number>`. An `artifact_redirects` row keeps each old
address, so `412/sketch` still reads the artifact that moved. The fold's answer
names each move as `artifact_moved`.

An initiative's fold records the ids it moved, in `moved_artifact_ids`. Undoing
the fold returns each artifact to the initiative under its old name, and drops
its redirect.

## A record's delete removes its artifacts by name, because their key refuses a cascade

`artifacts.record_number` is `ON DELETE RESTRICT`, where every other key onto a
record cascades. `delete_record` in `services/record_deletes.py` deletes the
record's artifacts first, then the record. The delete's answer names them as
`artifacts_deleted`.

The key refuses for the sake of code that predates artifacts. The release
before them deletes a record's row at the end of every fold. On a database that
holds artifacts, that release runs after a revert, and beside this one during a
rollout. A cascading key would let its fold delete every artifact on the folded
record, with no trail row holding the bytes. Under `RESTRICT` that fold fails,
and the bytes stay.

- *Rejected:* shipping the schema and the fold code a release before the write
  route. A revert of both releases would leave the same hazard. The key guards
  the bytes against any code that does not know them.
