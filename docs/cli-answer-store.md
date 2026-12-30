# The CLI keeps each tagged answer on disk and revalidates it

fleet runs slate's CLI as a process for every read, so nothing that a read returned survives the
process. One coordinator read 4,584 records over 46 hours, most of them again and again. So the CLI
keeps each answer that the API tagged with an `ETag`, and the next run of the same read sends the
tag back. Where the API answers 304, the CLI prints the kept body.

```go
// cli/internal/cli/client.go
httpClient.Transport = retryingTransport{next: revalidating{
    store: answerStore{dir: config.CachePath("answers"), bound: answerStoreBound},
    login: loginKey(deployment, source),
    next:  namingCaller(carryingUpkeepPass(carryingTrace(cmd, httpClient.Transport))),
}, pause: randomPause}

// revalidating.RoundTrip(req), for a GET only, in cli/internal/cli/answer_store.go:
//   a read that transport.AnswersRawBytes marks, such as an artifact's bytes, goes out plain
//   key := sha256(method, URL, login, each header the request carries at the store)
//   an entry kept under key sends its tag as If-None-Match
//   a 304 answers the kept body as a 200, under the 304's headers laid over the kept ones
//   a 200 with an ETag is kept once its body is read whole
//   a 304 whose kept body cannot be read sends once more with no tag
//   a store that fails to read or write is skipped, and the request goes out plain
```

Every read revalidates, so the store never answers without asking the API. An RFC 9111 caching
library was rejected for that reason: slate wants no freshness lifetime.

## Each entry belongs to one login and one set of request headers

The key holds every header that the request carries when it reaches the store, such as `Accept`,
which chooses between a resource and plain JSON. So when the CLI starts sending a header, the
answers that header selects are kept apart with no change to the store. The headers set below the
store select no answer to a GET: the bearer token, the trace, the baggage and the user agent.

The key also holds the login, so an answer kept under one login is never read under another. The
login is read from the credential path that the request goes out on:

| Credential | Login in the key |
| --- | --- |
| `token_command` in `config.toml` | the command's argv |
| `SLATE_CLIENT_SECRET`, a service | the issuer and the client ID |
| a person's stored login | the issuer, the client ID and the access token's `sub` |

A person's `sub` is read unverified from the token that the request is about to send, because the
API verifies the token and the store only tells logins apart. A token that is no JWT gives no
subject, and its reads skip the store.

## The store lives in the cache and holds 256 MiB

The store is `$XDG_CACHE_HOME/slate/answers`, else `~/.cache/slate/answers`, on Linux and macOS
alike. Its directory has mode 0700. Each entry is one file named for its key. The file's first line
is a JSON head with the tag, the URL, the 200's header and the body's size, and the body follows.
Each file is written to a temporary name and renamed into place, so a reader never meets half of
one. When a 304 answers the tag of an entry whose body is not the size its head names, the CLI
serves nothing from it, and sends the read once more with no tag.

The store trusts whoever can write its directory. Where several runs share one `~/.cache`, one
run's session could edit an entry that a later run prints as slate's answer. So a host that runs
sessions with a shell gives each run a cache of its own.

Past 256 MiB, the entries read longest ago leave first. A 304 marks its entry as read. Counting the
store stats every entry, so it runs at most once a minute across every process, and the store may
pass its bound by what one minute writes. A Go test timing that count on 13,000 entries took 28 ms
on the archlinux desk on 2026-12-28.

The bound comes from what the commonest reads answered on 2026-12-28, measured with curl against
production's API under the resource type:

| Read | Bytes |
| --- | --- |
| `slate show <issue>`, `/records/{n}`, seven issues | 13,818 to 30,817 |
| `slate show 4495`, an initiative | 144,941 |
| `/initiatives/board` | 862,520 |
| `/queue?step=build&free=true&autofixable=true&limit=500` | 325,034 |
| `/issues?status=open&limit=500` | 3,090,075 |
| `/claims?state=all` | 2,993,973 |
| `/worklogs` | 97,915 |

`otel.otel_traces` counted the distinct reads that the whole fleet sent on its busiest day,
2026-12-28 UTC. It read 3,082 distinct record URLs, 43 distinct queue URLs and 19 distinct claim
lists. Those come to about 62 MB of records, 57 MB of claims and 14 MB of queues, so about 135 MB
repeats in a day. A bound of 256 MiB holds that working set on one desk, with room for the
one-time pages that pass through it. A whole `/issues` page set, at 13.7 to 16.0 MB, fits too.

## The store keeps nothing from an API that sends no tag

An answer with no `ETag` is never kept. Against an API that tags nothing, the store stays empty
and each read goes out plain, so the CLI works the same against any slate release.
