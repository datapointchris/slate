# CLAUDE.md

slate is a work tracker built for coding agents: a FastAPI API over PostgreSQL in
`src/slate/`, and a Go CLI over that API in `cli/`. `README.md` covers running
it and its settings. `docs/index.md` lists the design pages, and
`docs/issues.md` is the model: readiness, order and closing, and
`docs/claims.md` covers claims.

## Layout

- `src/slate/api/` — the app (`main.py`), auth (`oidc_auth.py`, `callers.py`,
  `client_scopes.py`) and one router per resource in `endpoints/`
- `src/slate/models/`, `schemas/`, `services/`, `database/` — SQLAlchemy 2
  models, Pydantic schemas, the derivations reads share, and the session
- `src/slate/alembic/` — migrations; `alembic.ini` finds them as
  `slate:alembic`, so the installed package carries them
- `cli/` — its own Go module, `github.com/datapointchris/slate/cli`, built with
  cobra:
  - `internal/transport` sends each request and reads an error answer.
  - `internal/api` holds one method for each route that the CLI sends.
  - `internal/cli` holds the commands.
  - `go.mod` reaches `client/` through a `replace`.
- `openapi.json` — the API's OpenAPI document, written from its code
- `client/` — the Go module `github.com/datapointchris/slate/client`.
  oapi-codegen writes `types.gen.go`, `client.gen.go` and `server.gen.go`
  from `openapi.json`.
  `slatefake` serves the API in another repo's test.
- `tools/` — `write-api-spec`, `check-api-spec-is-current`, and forge's
  `openapi-breaking`. Its `go.mod` pins oapi-codegen for `write-api-spec`.
  That script runs it as `go -C tools tool oapi-codegen`.
- `tests/` — pytest, against a Postgres it starts itself
- `deploy/` — the kustomize base each API release publishes, `migrate/`
  applied before `app/`
- `release/` — the scripts `release.yml` and `validate.yml` run: each
  stream's version, the pinned tool installs, and the pinned copy of `deploy/`

## Commands

```bash
task setup                         # uv sync and the Go modules
task test                          # needs Docker: pytest starts a throwaway Postgres
task lint                          # ruff, mypy, gofumpt, go vet, golangci-lint; writes nothing
task format                        # ruff format and autofixes, gofumpt
task api-spec-write                # openapi.json and client/*.gen.go, from the code
task api-spec-check                # fails where either is stale
OIDC_ISSUER=https://auth.example.com task dev   # Postgres, migration and API on :8000
```

## Auth has one strategy: an OIDC bearer token

Every request carries an RFC 9068 access token from the issuer `OIDC_ISSUER`
names. The client id's prefix decides who is calling:

- `slate-cli-` is a person through the CLI's device login. The caller is an
  `OIDCIdentity`, and its `actor` signs what it changes: the token's
  `preferred_username`, else its opaque `sub`.
- `slate-svc-` is a service through the client-credentials grant. The caller
  is a `ScopedClient`, and reaches only the routes `client_scopes.py` lists for
  its scopes.

There are no users and no login sessions. Routes take `CurrentCaller` from
`api/callers.py`, and tests override `get_current_caller`.

**A new router goes in `RESOURCE_ROUTERS` in `api/main.py`.** FastAPI hands a
dependency the router-local path (`/{id}`), not the full template, so
`create_api` builds a `(method, endpoint) → template` table from that list. The
scope gate reads it. A router left out answers every scoped client with 403.

**A route that a claimed-record scope reaches takes `ClaimedRecord`** from
`api/claimed_records.py`, and its handler calls `claimed.require(record,
session, now)` before it writes. Its scope's row goes in `CLAIMED_RECORD_ROUTES`
in `client_scopes.py`. `create_api` refuses to start otherwise.
`docs/claims.md` says what the check compares.

`tests/api/test_client_scopes.py` writes two files to `tests/api/testdata/`.
`client-scopes.json` is the routes that each scope reaches.
`scoped-bodies.json` is the bodies that each scope may send where a handler
narrows it, each with the statuses it sets and the issue statuses it applies
to. Commit both when the scopes change.

**A CLI command declares the scopes that its routes need**, as its literal's
`Annotations`: `scopesForService(...)`, or `personOnly()` where a route it
sends is in no scope or the API refuses every scoped client its body. A service
grant asks for those alone, and `newAPIClient(cmd)` refuses a command that
declares neither. Where the flags decide which declared scope a run's requests
need, the run names that part with `narrowGrant` before `newAPIClient`, as
`issues edit` does. The CLI's service tests run every declaring command against
both files, and fail a run whose grant asks for a scope none of its requests
needed, so a declaration either file contradicts fails there.

## A command names its noun first, unless no one noun owns it

A command is `slate <noun> <verb>`. A noun that stands alone gets its own API
path. One that exists only on another record sits under that record's path, as
an issue's dependencies sit at `/issues/{id}/dependencies`. These commands sit
at the root instead:

- **`show` and `search` read every kind.** Ideas, initiatives, issues and
  pursuits share one number sequence, so no one noun owns a read across them.
- **`next` is the order to take the work in**, a question about all of it
  rather than about one noun. Its API path is `/queue`.
- **`vocabulary` is one read of the values that every noun's flags accept**,
  so it has no second verb to grow. Each list in it is named for the noun whose
  flag takes it.
- **`totals` sums the work over any record, worklog, repo or window.** A
  window's total counts tokens no worklog held, and a repo is no record, so no
  one noun owns the read.
- **`forecast` dates when each lane's open work finishes.** It walks every slot
  of both lanes, initiatives and free issues alike, so no one noun owns it.
  `docs/forecasts.md` says how.
- **`tui` opens every view**, a tab each, so no one noun owns it. `--view` opens
  at a tab, and `--once` and `--json` read one. `docs/live-board.md` says why.

A new command takes a noun unless no one noun owns what it reads.

## Reads derive, writes are audited

- **Every `is_*` flag on an issue is derived on every read** in
  `services/issue_readiness.py`. A client filters on those fields and never
  re-derives them.
- **Every write is audited in `audit_trail`** by a row trigger on each table,
  so no write path does anything for it. A new table's migration writes no
  trigger: once a migration run reaches head, `declare_audit_trail` writes each
  model's opt-outs into `audit_trail_tables`, and `audit_trail_reconcile()`
  attaches or drops each trigger to match, refusing a credential-named column
  still recorded. `SELECT * FROM audit_trail_targets` shows each table's state.
  The trigger runs as the schema owner, so `slate_app` reads the trail and
  cannot write it. pytest's Postgres holds both roles, migrates as `slate` and
  runs every test as `slate_app`. A test that seeds the trail takes the
  `app_writes_the_trail` fixture. The actor is the person's `actor` or the client
  id, set per transaction by `bind_actor`. `cost_moments` and `cost_amounts` opt
  out, because their rows mirror the warehouse's requests, and each report that changes them
  is audited on `agent_sessions`.
- **An opt-out from the trail says why it leaves no held score stale.**
  `score_all` holds one derivation of every score until the trail shows a
  commit, as `services/trail_marks.py` reads it. A write with no trail row ends
  no derivation. Scored reads then keep the scores from before it for up to
  `HELD_FOR`. `UNRECORDED_WRITES` in that file names the audited row that each
  opted-out table is written beside, or says that no score reads it.
  `test_score_memo.py` fails until a new opt-out is listed there.
  `TAKEN_ONCE_HELD_FOR_PASSES` names each audited table whose writes end no
  derivation, because they arrive in streams: a session's reports.
  `docs/weights.md` says what else ends a derivation.
- **Every committed title and summary is scored for hard-to-read sentences
  after the write**, by a session listener in
  `hard_to_read_sentence_checks/written_text.py`, so no write path calls it.
  Each kind's model names its checked columns in `CHECKED_TEXT`, and a kind
  that declares none fails at import. `docs/hard-to-read-sentence-checks.md` says why the write
  never waits on the answer.
- **A record's changes reach a new table through its single-column `ON DELETE
  CASCADE` key** onto the record or a row hanging off it. `slate show` reads
  that list from the models. A table linked any other way is added by hand in
  `services/record_changes.py`, or its writes never print there.
- **A write answers an envelope that names everything else it did.** The
  handler takes `Effects` from `services/write_effects.py`, calls `did()` for
  each change beyond the request and `warn()` for each condition it went
  through despite, and returns `effects.answer(schemas.<Kind>Written, ...)`.
  `docs/records.md` gives the shape. The CLI prints it through `reportWrite`.
- **Each route answering a record also serves it as a resource.** It takes
  `@serves_resource(<schema>)` under the router's decorator and a
  `shape: Shape` parameter, and returns `shape.answer(<default answer>)`, all
  from `api/resource_answers.py`. When a route lacks them, it answers the
  default even where `Accept` names `application/vnd.fleet.resource+json`.
  `docs/records.md` gives each answer's shape. `test_resource_answers.py`
  writes `tests/api/testdata/resource-answers.json`. client/'s suite decodes
  that file, so commit it when an answer changes.
- **A read that takes `fields` declares what it cuts**, from
  `api/field_selection.py`. A resource route takes
  `@selects_resource_fields(<kinds>)` and cuts through its `Shape`. Any other
  route takes `@selects_answer_fields(answer_space(<schema>))` and returns
  `selection.answer(<default answer>)`. Each takes a `selection: Fields`
  parameter and hands `selection.needs` to its composer, which skips each
  derivation that no selected path needs. The PATCH on an issue, initiative
  or idea takes `@selects_resource_fields` too, and hands `selection.needs`
  to the composer of its answer. A cut answer goes out under the
  resource media type or `application/vnd.slate.selected-fields+json`, with
  `Slate-Fields` naming its paths, and plain JSON stays whole. A `status` key
  that its kind's `FieldSpace` leaves undeclared composes every derivation.
  `docs/records.md` gives the grammar.
- **Every GET route declares what its answer reads**, directly above its
  `def`: `@versioned(reads=..., clocks=...)` from `api/read_declarations.py`,
  or `@answers_untagged(because=...)`. `reads` names each table that the trail
  mark does not count, and `clocks` each input that moves with no write. The
  route then answers 304 to an unchanged read, and one composition serves every
  caller at a version. `test_conditional_reads.py` fails a route that declares
  nothing, or reads a table that it does not declare. Add the new route's read
  to `READS` in `tests/api/get_route_reads.py`. `docs/conditional-reads.md`
  says what each route declares and why.
- **A read answering with a list takes `RowLimit` and `apply_row_limit`** from
  `services/row_limit.py`. A hand-declared `limit: int | None` lets a negative
  reach SQL and reads `limit=0` as every row.
- **A route that reads or writes one record names it on its span** with
  `name_record` from `tracing/named_work.py`, where it resolves it: in a path
  dependency, or in the handler for a body, a filter or a create. Never for a
  record it only references. The same call names it on the request line.
  `docs/tracing.md` gives the rule.
- **A handler is `def` unless it awaits something.** The session is
  synchronous, and an `async def` handler calling it holds every other request
  on the event loop.
- **A request under `/api/v1` holds one of the pool's 15 places** in
  `api/connection_admission.py` until its answer is sent. When a request awaits
  something that holds no connection, such as another request's composition,
  it waits inside `place_given_up`. Otherwise a crowd of such waiters fills the
  gate. `docs/connection-admission.md` says why the places match the pool.
- **The session never autoflushes**, in production and under test. A query
  reading rows the same request already changed flushes first, or it reads
  them as they stood.

## The OpenAPI document is written from the code

- **When a change touches a route or a schema, commit what `task
  api-spec-write` writes**: `openapi.json` and every `client/*.gen.go` file.
  The pre-commit hook and CI run `tools/check-api-spec-is-current`. That
  script refuses a stale copy.
- **forge's `openapi-breaking` hook runs `oasdiff breaking --fail-on ERR`
  against the base's `openapi.json`**, at each commit and in CI's hooks job.
  A published client decodes what it was generated from, so a removed answer
  field or route fails the pull request. Adding one passes. Where no base is
  named, as on a hand-run release, the newest `client/v*` tag's document is
  the base. The registry's `openapi_specs` entry names that glob. A base that
  cannot be fetched fails the hook. When a release breaks a reader on purpose,
  `.oasdiff.yaml` names each break under `err-ignore`.
- **Every request body and answer derives from `WireModel`**, directly or
  through `RecordModel`. Each answer's schema then requires every field that
  has a default. The generated client decodes such a field as a value rather
  than a pointer.
- **A route's operation id is its collection and its handler's name**, as
  `issues_read_many`, set by `operation_id` in `api/main.py`. The generated
  client names each request function after it. oasdiff alone rates a renamed
  operation id as info. forge's script raises it to an error, so the
  breaking-change check fails a renamed handler. The script raises a removed
  request field too, because the API drops an unknown key without a word.
- **oasdiff passes a renamed schema class, though its Go type is renamed with
  it.** A Go reader in another repo breaks on that rename. The CLI's build
  fails only where `generated_types.go` names the type.
- **oasdiff passes a route's first query parameter, though oapi-codegen then
  adds a `params` argument to each of its Go functions.** A caller in another
  repo, such as fleet's `VocabularyReadWithResponse(ctx)`, stops compiling at
  its next bump of `client/`. Name each such route in the pull request's risk
  section.
- **A header declared on a route's 200 turns its generated strict-server answer
  type into a struct of `Body` and `Headers`.** Every fake built on that type
  breaks, `client/slatefake` among them. So `ETag` and `Slate-Fields` stay out
  of the document, and the `fields` parameter's description names the header.
- **`FIELD_GROUPS` in `api/openapi_field_groups.py` publishes each base class
  that many answers carry flat as a schema of its own.** `ScoreStanding` and
  `BoardCounts` are two such groups. No route names one, so
  `client/oapi-codegen-types.yaml` sets `skip-prune` to keep its type.
- **The CLI decodes into the generated types**, aliased under the CLI's names
  in `cli/internal/api/generated_types.go`. `api.Project` reads a field group
  out of an answer by copying each JSON key. Project panics where the group
  names a key that the answer's type lacks, so a rename fails a test rather
  than decoding as zero. Request bodies stay hand written, so a body sends
  only the keys that the CLI sets.

## Schema rules

- **Every `*Update` field may be omitted.** A field over a NOT NULL column is
  `NotNull[T] = None`, so an explicit null answers 422 rather than reaching the
  column as a 500. `test_update_schemas_refuse_null.py` walks every schema.
- **A time column is one of two kinds.** A moment that happened is
  `DateTime(timezone=True)` and its request field is `AwareDatetime`. A calendar
  day is `Date`, its request field is `date`, and it never travels as a
  timestamp. A bounded read takes `since` and `until` through `TimeWindowQuery`,
  and reads a `Date` column in the `timezone` query parameter, else UTC.
- **The CLI decodes a day as a `string`, never a `time.Time`.** `time.Time`
  refuses a bare day, so one dated row would fail a whole list.

## Migrations

- **A revision comes from `uv run alembic revision --autogenerate`,** never a
  hand-written id. Autogenerate does not see sequences, rows in lookup tables
  or triggers, so a migration adds those by hand, as the first one does.
- **A migration keeps the API one release behind working.** The API rolls out
  beside the release before it, so a column is added before code reads it and
  dropped only after no running code does. A type change goes through a new
  column. `tests/migrations/test_schema_removals.py` fails a migration that
  removes a table or a column, unless its `REMOVED_ONCE_UNREAD` lists it.
- **A migration that makes a column NOT NULL fills its NULL rows first.** A
  database restored from before it, or one installed from an older release,
  still holds them, and the `ALTER` fails on the first.
- `uv run alembic check` after a model change reports any drift between the
  models and the migrations.

## Logging

structlog writes one JSON object per line to stdout, through the stdlib root
logger, so uvicorn's and alembic's lines come out the same way.
`RequestLoggingMiddleware` logs each request once, under its `X-Request-ID`,
a handler that raised included. A line written under a span carries its
`trace_id` and `span_id`.
A client's 4xx logs at warning and only a 5xx at error.

## Each release stream is a tag prefix moved by its own paths

`release/resolve-version` versions each stream with svu, from conventional
commits.
Only a `feat:`, a `fix:` or a breaking change releases. Any other type,
`refactor:` included, releases nothing on its own, so a migration under one
reaches the cluster with the next commit that does release.

- **`cli/vX.Y.Z` moves on commits touching `cli/`, or a module that
  `cli/go.mod` replaces with a local path, such as `client/`.** The binary
  compiles that module, so a change to it changes the CLI. `slate update`
  reads only the `cli/` prefix.
- **`client/vX.Y.Z` moves on commits touching `client/`.** The Go module proxy
  reads a subdirectory's module from a tag under that prefix. Its GitHub
  release is never marked Latest.
- **`vX.Y.Z` moves on commits touching what the image is built from**:
  `.dockerignore`'s allowlist, the Dockerfile, `.dockerignore` and `deploy/`.
  The release reads the allowlist, so a file that the image starts copying is
  admitted there and nowhere else.
- **The API's tag is pushed before its image**, so a re-run finds the tag on
  its own commit and finishes that release rather than cutting another.
- **A tag with no published GitHub release stops the stream.** The next run
  refuses to bump past it and names the run to re-run.
- **A new setting is an environment variable**, listed in README's table and
  supplied through ConfigMap `slate-settings`. A value written into `deploy/`
  would be the same in every cluster that applies it.
- **The `kubernetes-manifests` pre-commit hook checks what `deploy/` renders.**
  `validate.yml` runs it, and a release waits on that workflow. Only the
  release runs `release/pin-manifests`.
