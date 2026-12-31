# slate

A work tracker built for coding agents. Ideas hold the work that nobody has
taken on, with their score and the refs that they rest on, until promotion
makes each an initiative or an issue under the same number. Issues carry their dependencies, labels and the
initiative they ship toward. Ideas, initiatives and issues carry tags from a
short closed list, and an issue reads its initiative's tags as its own. Each
also carries refs, the keys or URLs that it came from, and each list narrows
to the records carrying a ref with a given prefix. Ideas, initiatives and issues in no initiative
join pursuits, the few finite conditions that a stretch of work brings about, each toward one of
the fleet vision's big ideas and able to name the command that measures it. A pursuit's roadmap
orders its members in phases, and an issue in an initiative reads its initiative's pursuits.
Any record keeps versioned documents, such as its design and plan, and comments
on the record or on one line of a document.
`slate next` lists every kind of open work in the order to take it, each with
its step, and the work that someone holds apart. A claim is a lease on a record
that expires, so two agents never hold the same issue and a dead one never holds
it for long. Every claim is kept after it ends, as the record's history. Every
write is audited, so `slate show` prints who changed what on a record, and
when.

These parts share this repository:

- **The API**, in `src/slate/`: FastAPI over PostgreSQL, with Alembic
  migrations. It trusts bearer tokens from one OpenID Connect provider.
- **The CLI**, in `cli/`: a Go client over the API, `slate <noun> <verb>`, with
  `--json` on every read and write. A record's `--json` prints the API's
  resource answer unchanged. A write prints everything it did beyond the
  request, and each warning it went through despite.
- **The Go client**, in `client/`: the module
  `github.com/datapointchris/slate/client`. oapi-codegen generates it from
  `openapi.json`, the API's OpenAPI document. The API's code writes that
  document. Package `slateclient` holds a typed request function for each
  route, and the strict server interface. `client/slatefake` serves that
  interface in a test. Another service then tests its reads of slate against
  the API's own shapes.

`docs/issues.md` explains the model: what makes an issue ready, how the queue
is ordered and why some things are not built. `docs/claims.md` explains
claims, `docs/worklogs.md` worklogs, `docs/sessions.md` the tokens each
agent session spent and fleet's job that reports them from the warehouse,
`docs/totals.md` the totals of the work over any record, repo or window,
`docs/forecasts.md` when each lane's open work finishes and what each planning
step's review caught, `docs/ideas.md` ideas, `docs/tracing.md` the trace that each request joins, and
`docs/index.md` lists every page.

## Running the API

```bash
OIDC_ISSUER=https://auth.example.com docker compose up --build
```

That starts Postgres, runs the migrations to head and serves the API at
`http://localhost:8000`. `/health` answers while the process is up, and
`/ready` once Postgres has answered once. A later Postgres outage leaves it
ready, and each request answers 503 until Postgres is back. The API's routes
are under `/api/v1`, and its OpenAPI page is `/api/v1/docs`. It admits 15
requests there at once, one per pooled connection. When a request finds no
place within its wait, it answers 503 with `Retry-After`, as
`docs/connection-admission.md` says.

### A local API signs its callers in through the test suite's stub issuer

`tests/identity_provider_stub.py` serves a discovery document and a JWKS, and
signs tokens with one RSA key. Its issuer URL has to be one that the API's
container reaches, such as Docker's bridge gateway on Linux:

```bash
uv run python tests/identity_provider_stub.py serve --key-file /path/to/stub-key.pem \
    --host 0.0.0.0 --port 9400 --issuer http://172.17.0.1:9400
OIDC_ISSUER=http://172.17.0.1:9400 docker compose up --build
```

`serve` creates the key file where none exists. The CLI then takes a person's
token from the stub's `token` verb, through `$XDG_CONFIG_HOME/slate/config.toml`:

```toml
api = "http://localhost:8000"
client_id = "slate-cli-local"
token_command = ["uv", "run", "--project", "/path/to/slate", "python",
  "/path/to/slate/tests/identity_provider_stub.py", "token",
  "--key-file", "/path/to/stub-key.pem", "--issuer", "http://172.17.0.1:9400",
  "--client-id", "slate-cli-local", "--username", "river"]
```

A `slate-svc-` client id with `--scope` flags signs a service's token instead.

### Settings

Every setting is an environment variable. A `.env` file in the working
directory is read first where one exists, and the environment outranks it.

| Variable | Default | What it sets |
| --- | --- | --- |
| `OIDC_ISSUER` | required | The provider whose RFC 9068 access tokens the API accepts |
| `SLATE_OIDC_CLI_CLIENT_ID_PREFIX` | `slate-cli-` | The client ids a person's CLI logs in as |
| `SLATE_OIDC_SERVICE_CLIENT_ID_PREFIX` | `slate-svc-` | The client ids a service authenticates as |
| `PUBLIC_URL` | unset | The address clients reach the API at. Set, it serves RFC 9728 metadata naming the issuer |
| `POSTGRES_HOST` | required | |
| `POSTGRES_PORT` | `5432` | |
| `POSTGRES_USERNAME` | required | |
| `POSTGRES_PASSWORD` | required | |
| `POSTGRES_DB` | required | |
| `SLATE_CHECK_HEAD_ROWS` | `30` | How many rows at the head of the queue come due for a check at `SLATE_CHECK_HEAD_DAYS` |
| `SLATE_CHECK_HEAD_DAYS` | `7` | How old a head row's last check is when it comes due again |
| `SLATE_CHECK_DAYS` | `30` | How old any other open record's last check is when it comes due again |
| `SLATE_STEP_RULE` | unset | The rule that decides which planning steps run, which `slate initiatives steps` and `slate issues steps` print beside the history. Unset, they say that no rule is named |
| `LOG_FORMAT` | `json` | `json` for one object per line, `console` for a terminal |
| `LOG_LEVEL` | `INFO` | A Python logging level name |
| `OTEL_TRACES_EXPORTER` | unset | The exporters to run, from those `docs/tracing.md` lists. Unset, `otlp` where an OTLP endpoint is set, else nothing exports |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | The OTLP/HTTP receiver that takes the spans and log records. Every other `OTEL_*` variable that the SDK reads applies too |
| `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT` | unset | The receiver that takes the log records alone, such as a sentence check that got no answer |
| `SLATE_EXPORT_RESOURCE_CHANGED_LOGS` | unset | `true` exports each committed write as `slate.resource_changed` log records. Turn it on once the log collector routes that kind to a table of its own |
| `HARD_TO_READ_SENTENCES_URL` | unset | The service that scores each title and summary after the API writes it. Unset, nothing is scored |
| `FLEET_API_URL` | unset | The inbox that takes the `flagged-text` report in a check's answer, at `POST /inbox/reports` |
| `FLEET_CLIENT_ID` | unset | The client that files that report, signing in at `OIDC_ISSUER` with the client-credentials grant |
| `FLEET_CLIENT_SECRET` | unset | That client's secret. With any of the three unset, the API logs each report and files none |

Each request continues the caller's `traceparent`, and its span names the
record its route is about. `docs/tracing.md` says what each span carries.

### The image

The `Dockerfile` builds the API's image, the same one `docker compose` runs.

- It runs as uid and gid 10400, and owns none of its own files, so its root
  filesystem can mount read-only.
- Migrations are a separate step in the same image:
  `python -m slate.database.migrate`, which runs `alembic upgrade head`. Run
  it before the API starts, as the compose file's `migrate` service does.
  Each migration stays compatible with the API one release behind, so the two
  can overlap during a rollout. For the same reason, the step leaves a
  database a later release migrated as it is and exits 0, so an earlier
  release can be rolled back to.
- SIGTERM stops new connections and drains the ones in flight for up to ten
  seconds before the process exits.
- Logs go to stdout. Each request is one line carrying its `X-Request-ID` and
  its trace, and `/health` and `/ready` are not logged.

### On Kubernetes

Each API release pushes `deploy/` to
`oci://ghcr.io/datapointchris/slate/manifests:<version>`, with the image named
by digest. It holds two kustomize paths:

- `migrate/` runs `python -m slate.database.migrate` as a Job.
- `app/` runs the API as a Deployment behind the Service `slate-api`.

Apply `migrate/`, wait for its Job to complete, then apply `app/`. With Flux,
that is one `OCIRepository` and two `Kustomization`s. The migration's sets
`wait: true`, so it is Ready only once its Job completes, and the app's names
it in `dependsOn`. The Job carries Flux's force annotation, so a new release
replaces it. Applied without Flux, delete the finished Job first.

The cluster supplies what the base leaves out:

- A ConfigMap named `slate-settings`, holding the settings above, all but the
  Postgres login.
- Two Secrets holding the Postgres login as `POSTGRES_HOST`, `POSTGRES_PORT`,
  `POSTGRES_USERNAME`, `POSTGRES_PASSWORD` and `POSTGRES_DB`. The migration
  Job reads `postgres`, whose role owns the schema. The API reads
  `postgres-app`, whose role needs `SELECT`, `INSERT`, `UPDATE` and `DELETE`
  on every table and `USAGE` on every sequence, and no right to change the
  schema. Default privileges from the owner give it the same on what a later
  migration creates.
- A route to `slate-api` reaching `/.well-known/oauth-protected-resource` as
  well as `/api/v1`, at the address `PUBLIC_URL` names.
- Each NetworkPolicy that the pods need to reach Postgres and the issuer.

Both pods run as the image's own uid under the restricted Pod Security
profile, on a read-only root filesystem.

The release signs the image and the manifests with Sigstore, as this
repository's release workflow on `main`. Check a version before applying it:

```bash
cosign verify \
  --certificate-identity https://github.com/datapointchris/slate/.github/workflows/release.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/datapointchris/slate/manifests:<version>
```

A Flux `OCIRepository` checks the same identity on every revision:

```yaml
verify:
  provider: cosign
  matchOIDCIdentity:
    - issuer: ^https://token\.actions\.githubusercontent\.com$
      subject: ^https://github\.com/datapointchris/slate/\.github/workflows/release\.yml@refs/heads/main$
```

## The CLI

```bash
cd cli && go build -o slate . && ./slate --help
```

`slate tui` opens a live board of the initiatives, with the total, each band
of score and each initiative's progress on one set of columns. Its queue tab lists every
kind of open work in the order `slate next` takes it, the claimed work apart, and says
what set each row's place, with a spark of each slot's placed score by day. Its plans
tab counts the paths each pair of plans shares, its rounds tab groups one plan's
issues by the round each can start in, and its forecast tab dates each lane's slots,
naming why an undated one has no date. Its repos tab puts each
repo on the same columns, with its closes per week and how long its ready issues
have waited. Its ideas tab lists every open idea, newest first, narrowed
by pursuit or tag. Its documents tab groups every document under its record, the
newest written first, and opens a document's latest version with its line comments.
Its pursuits tab is each pursuit's standing against the focus, and charts each
pursuit's usage by day beside its share, with its roadmap's phases. Its worklogs tab lists the live, the expired
and the newest ended worklogs, and unfolds each into its sessions and links beside its
amounts by kind and its record's total. From the board you pin work, move an issue within its initiative, open a Claude session
on a row, and open a pull request an issue's worklogs hold in `prs`.
`docs/live-board.md` says why it has that shape.

`slate auth login https://slate.example.com` reads the API's RFC 9728 metadata
for the provider, logs in with the device authorization grant as
`slate-cli-<short hostname>`, and writes `~/.config/slate/config.toml`. The
token is kept in the OS keychain.

A service sets `SLATE_CLIENT_SECRET` and names its own client in the config
file. It then uses the client-credentials grant and stores nothing. A service
reaches only the routes its scopes list:

| Scope | Reaches |
| --- | --- |
| `slate.records.read` | reading the vocabulary, reading any record by number and the change feed of every write, searching every kind, listing and showing issues, initiatives, ideas, pursuits and each pursuit's roadmap, tags and labels, the queue `slate next` reads and its slim board, who holds which claim, worklogs, documents, comments, the checks on an issue or initiative and the order they come due, a session's amounts, the work's totals, the focus with each pursuit's standing against it, the weights in force with every earlier row, the cost rates in force, the estimate's fitted set in force with every earlier set, each record's score and estimate, each grouping of an initiative's open issues priced, each open record's placed score by day, the paths that each pair of plans shares, each lane's forecast, each planning step's history and an issue's depth, and what an upkeep pass would act on, with each pass and its brief |
| `slate.claims.hold` | holding a claim on a record or on the head of the ready issues, and extending, releasing, waiting on and resuming one, under the service's own client id |
| `slate.comments.write` | commenting on any record, or on one line of its document, under the service's own client id |
| `slate.documents.write` | writing the next version of a document on any record, under the service's own client id, which keeps every earlier version |
| `slate.claimed-record-comments.write` | commenting as `slate.comments.write` does, only on a record whose live claim the comment's session holds |
| `slate.claimed-record-documents.write` | writing a document's next version as `slate.documents.write` does, only on a record whose live claim the version's session holds |
| `slate.claimed-record-artifacts.write` | writing an artifact's next version under the service's own client id, only on a record whose live claim the version's session holds |
| `slate.checks.request` | marking an issue or initiative to be checked next, and withdrawing the mark |
| `slate.focus.write` | setting a focus, which ends the one in force, and ending one with a reason |
| `slate.issues.close` | closing an issue not yet closed |
| `slate.records.plan` | filing an incoming issue that carries no pin, setting an issue's initiative, acceptance and paths and the outside event it waits on, adding and removing what an issue or an initiative waits on, moving an issue among its initiative's issues, and creating and editing initiatives, reading a pursuit to place one in it |
| `slate.records.recheck` | accepting an incoming issue, completing or canceling one not yet closed with its reason or the issue it duplicates, and rewriting an issue's title and description, each in an update of its own, and adding a check on an issue or initiative under the service's own client id |
| `slate.pins.carry` | filing an incoming issue pinned for the person who chose it first, naming that person and the ref that carried their choice, such as a capture marked now. It pins nothing else |
| `slate.ideas.write` | filing an idea with its refs |
| `slate.refs.write` | linking refs to an existing issue, initiative or idea, under the service's own client id |
| `slate.worklogs.write` | starting and linking a worklog under the service's own client id, and joining, editing and finishing one it opened |
| `slate.worklogs.observe` | joining a session that commits nothing, such as a pull request's reviewer, to a live worklog another client opened |
| `slate.sessions.write` | reporting the tokens an agent session spent, which replaces that session's last report |
| `slate.upkeep.run` | opening the one upkeep pass, renewing its lease, leaving findings as judged, and finishing it, which fits the estimate's constants once the newest fitted set is a week old or the weights changed since it |
| `slate.initiatives.fold` | folding one initiative with no pitch or design document into another, which moves its issues and every row on its number |
| `slate.records.judge` | judging what an issue, initiative or idea is worth per week, with its reason, which its score reads |
| `slate.weights.write` | applying a weights file as the weights in force, which keeps every earlier one |
| `slate.cost-rates.write` | pushing the cost rates that the size gate and each initiative's priced groupings read, which keeps each rate the push leaves out or counts too few events for |
| `slate.changes.export` | sending named change events to the log collector again, for a job that finds an event missing downstream. It writes nothing |

No scope deletes anything. None promotes or folds an idea, and none edits an
idea's fields other than its benefit. A service
files one with `slate.ideas.write`. The idea's placed score sets its place in
the queue.
A `--ref` given while filing rides the scope that files the record.
`src/slate/api/client_scopes.py` holds the exact routes.

An issue update from a service passes only where one scope it holds admits
the whole body. A client holding `slate.records.plan` and
`slate.records.recheck` sends an initiative and a description in two updates, and
one update carrying both is refused, naming why each scope refuses it.

Each command asks the grant for the scopes that its own routes need, and no
others. Its `--help` ends with them under `Service scopes:`, so register a
service client for the scopes of the commands it runs. Where a command's flags
decide which of those its request needs, a run asks only for that one:
`slate issues edit` asks for `slate.records.recheck` when it changes only the title
or the description, and `slate.records.plan` otherwise. `slate ideas create` adds
`slate.records.read` only when a `--pursuit` names a pursuit by name, which it
reads for the number. An edit of an issue, initiative or idea
adds `slate.records.judge` when it carries `--benefit-per-week`. `slate issues create` asks for
`slate.pins.carry` in place of `slate.records.plan` when it carries `--pin-for`. It adds
`slate.records.read` only when it names an initiative, a label, a tag, a pursuit by name, or a session
whose worklog it reads. `slate comments add` and `slate documents write` each reach their route
under an unclaimed scope or its claimed-record scope alone. A grant asks for the unclaimed one, and
asks for the claimed-record one only where the provider refuses the first. A command no scope reaches, such
as `slate labels create`, says so there, and refuses a service before asking.
`slate auth status` asks a grant for each scope in the table alone. Its text
lists the scopes that the client holds. `--json` gives each scope's `grant`:

- `granted`, a token carrying it.
- `refused`, the provider refusing it.
- `unknown`, an answer about the client or the provider, or none.

So a wrong secret answers every scope `unknown` with `session` `rejected`. A
client registered for no scope answers every one `refused`. A provider failing
one probe leaves the others' answers standing.

`slate auth token` asks the same, then one grant for every scope found held.
It leaves out a scope that the provider did not answer, with a warning on
stderr.

A provider says a scope is missing in one of two ways, and slate reads both:

- **It refuses the whole request with `invalid_scope`**, as Authelia does. A
  command reports the scopes it asked for. `auth status` answers that scope
  `refused`.
- **It grants a narrower token and names what it granted** in the response's
  `scope`, as RFC 6749 §3.3 and §5.1 allow. A command refuses the token before
  calling the API, naming the scopes left out. `auth status` answers each one
  left out `refused`.

A response naming no `scope` granted every scope asked, as §5.1 says.

`--repo` takes a repository name. Where a registry of names exists, the CLI
refuses one it does not hold, so a typo cannot file work under a repo nobody
reads. It reads `$SLATE_REPOS_REGISTRY`, then `repos_registry` in
`~/.config/slate/config.yml`, then `~/.local/share/slate/repos.json`. With no
registry, any name passes. An entry's `path` names the repo's checkout, where
`C` in `slate tui` opens a Claude session on that repo's work.

`claude_session_skills` in the same `config.yml` names the skill that the
session runs on each kind of record. For a kind left out, the session reads the
record alone. It then says what it would do before changing anything.

```yaml
claude_session_skills:
  idea: shape-idea
  initiative: run-initiative
  issue: fix-issue
```

The exit status says who has to act, so a program calling slate never reads the
message:

| Status | Means |
| --- | --- |
| 0 | it worked |
| 1 | slate answered and refused, or the record is not there. Also a write that reached slate and lost its answer or got a 502 or 504, so read the record before sending it again, and a failure that a rerun meets again, such as a refused TLS certificate |
| 2 | the command line was wrong |
| 4 | no whole answer came: never sent, timed out, reset, cut short, or a 429 or 5xx, so the same command run later can succeed |
| 5 | a login, token, scope or config stopped the request, so a person has to fix it |

`slate auth status` and `slate config show` exit 1 for a login or config that is
missing, because that is what they report.

## Releases

A push to `main` releases what its conventional commits earned, in streams
that move apart:

- **The CLI, tagged `cli/vX.Y.Z`,** when a commit touched `cli/` or
  `client/`. The binary compiles both. Its GitHub release carries a `slate`
  archive per platform, and `slate update` replaces a released binary with the
  newest.
- **The API, tagged `vX.Y.Z`,** when a commit touched what the image is built
  from or `deploy/`. It publishes `ghcr.io/datapointchris/slate:<version>` and
  the manifests above.
- **The Go client, tagged `client/vX.Y.Z`,** when a commit touched `client/`.
  `go get github.com/datapointchris/slate/client@vX.Y.Z` reads the module from
  the tag. The tag's GitHub release lists the changes.

Every stream stays on 0.x, so a breaking change bumps the minor version.

## Development

```bash
task setup
task test     # pytest starts a throwaway Postgres in Docker
task lint
task api-spec-write   # openapi.json and the Go client, from the API's code
```

A change to a route or a schema commits what `task api-spec-write` writes.
`task api-spec-check` refuses a stale copy, and so do the pre-commit hook and
CI. forge's `openapi-breaking` hook runs `oasdiff breaking` against the base's
`openapi.json`, at each commit and in CI. It
refuses a change that breaks a client on the wire, such as a removed answer
field, request field or route, or a renamed operation id. The check passes a
renamed schema and a request field made optional. Each of those still changes
a Go type in the published client.

`task` lists the rest.

## License

MIT
