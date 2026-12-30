# Sessions

An agent session is one run of a coding agent, keyed by the id that its runtime
gave it: `$CLAUDE_CODE_SESSION_ID` for Claude Code. slate records a session the
first time it holds a claim, joins a worklog, links a commit or reports what it
spent. `slate sessions` is the CLI, and the API serves it under
`/api/v1/sessions`.

## A session spends amounts by kind, and the weights in force price them

Each amount names one kind. A Claude Code session reports four:

| Kind | Claude's usage field | What it is |
| --- | --- | --- |
| `uncached_input` | `input_tokens` | input read without the prompt cache |
| `cache_write` | `cache_creation_input_tokens` | input written to the cache |
| `cache_read` | `cache_read_input_tokens` | input read from the cache |
| `output` | `output_tokens` | what the model wrote |

Another reporter names its own kinds, such as `hours`. The weights in force
give each kind a weight ([weights.md](weights.md)). A cost is each amount times
its kind's weight, summed, in the weights' unit. These reads price such a cost:

- focus usage ([focus.md](focus.md))
- a record's estimate and its score ([weights.md](weights.md))
- the forecasts, and the history of planning steps and of like issues
  ([forecasts.md](forecasts.md))

Totals and a session's own read carry the amounts by kind and never sum across
kinds.

A kind the weights leave out counts at weight 0. slate keeps it rather than
refusing the report, because a reporter can start spending a kind before
anyone declares it.

- A report carrying such a kind warns `kinds_undeclared`.
- Applying weights that leave out a reported kind warns the same.
- `GET /weights` lists each under `undeclared_kinds`, with its amount in all.
  `slate weights show` prints them at weight 0.

A counted kind is a count of events rather than a cost, so no weights declare
it and it warns nothing. `COUNTED_KINDS` in `services/cost_amounts.py` lists
each one. Today it lists `compactions`, which a reporter sends as 1 on each
compaction's moment. `weighted_cost` counts it at weight 0. Estimates keep
its percentiles for the size gate, drawn only from the records whose work the
reporter measured ([weights.md](weights.md)).

## A session's spending is stored as moments, each with its amounts by kind

`cost_moments` holds one row per moment that a session reported. Each row
holds when it was spent, its model, the subagent whose thread spent it, and
the worklog span that held the session then. `cost_amounts` holds one row per
moment and kind that it spent there, with the amount. A moment's key is the
reporter's own, and an amount's is that key and the kind. Neither has a
surrogate, because each row mirrors what the reporter already names. For
Claude Code a moment is one model request, a compaction's included. Deleting a
moment deletes its amounts.

Claude Code can continue a session under a new id. The new transcript repeats
the parent's messages, with their ids. So the session that reports a key first
holds it. The moment's key is unique, so the table holds that rule. A later
report naming the key changes neither the moment nor its amounts, and warns
`moments_held_by_another_session`. Each moment then counts once.

A moment is the grain at which any window can split. A seven-day window, or one
day in any time zone, may cut through a span. A moment falls on one side of
every edge. A count of moments counts `cost_moments` rows, whatever kinds each
reported. `slate totals` sums them over any record, worklog, repo or window
([totals.md](totals.md)).

## Reads over every span sum an hourly rollup that triggers keep exact

`span_hour_amounts` holds the amounts already summed by span, UTC hour and kind.
Five reads cover every span:

- the focus's usage
- the scores' spend
- the estimates' history
- the forecasts
- the step recommendations

Each of them sums these rows. On 2026-12-28 the rollup held 82,272 rows, and
`cost_amounts` held 3,936,076. Before the rollup, each 30-day sum joined about
1.4M amounts by full scans of both tables. Slate ran that sum some 700 times in
15 minutes, and it held slate's database.

Triggers on `cost_moments` and `cost_amounts` keep the rollup equal to those
tables in the transaction of each write:

- an amount added, grown or deleted
- a moment deleted, with its amounts
- a moment moved to another span or hour, including the move to no span that
  deleting its span makes

Each bucket counts its amount rows. The trigger deletes a bucket once it holds
none. So a span with no reported moment still reads as having no sum, never
zero. When a window's edge cuts an hour, `spent_in_stretches` in
`services/cost_amounts.py` reads that hour's moments instead, through the
`spent_ts` index. So a sum over any window stays exact. One session's read
still sums that session's moments, through the session's index.

- *Rejected:* caching the derived scores and reading the focus factors from
  them. Each cache miss paid for the whole sum again, and timed out under load.

- *Rejected:* one table, with the moment's columns on each kind's row. Only
  code kept a key with its first session there. A count of moments had to count
  distinct keys, or assume that every moment reports the same kinds.
- *Rejected:* one row per span with its sums. A window whose edge cuts the
  span would need the sum split by time, which the row cannot give.
- *Rejected:* one column per token kind. A kind beyond the four would need a
  migration, and weights could not price it.
- *Rejected:* the audit trail on these rows. Each report replaces a session's
  rows wholesale. The warehouse already keeps the requests they mirror. Each report that
  changes them sets `agent_sessions.usage_reported_ts`, and that row's audit
  names who reported. A report that changes nothing is not audited.

## Each moment goes to the span that held it

A span holds the moments from its `started_ts` up to its `ended_ts`. A span
still open in a worklog whose claim ended or ran out stops where the claim
did, and every read gives that moment as its `ended_ts`. A moment that no span
holds is the session's alone, so a window's total
includes time outside every worklog. A session is in one worklog at a time
([worklogs.md](worklogs.md)), so each moment lands in one place.

The API places each moment when the report arrives. It compares the
moment's `spent_ts`, on the agent's clock, with the span's times, on the
API's.

Deleting a record deletes its worklogs and their spans. Their moments stay,
as the session's alone, so a window still counts what they spent.

## A report replaces the session's last one

`PUT /sessions/{id}/amounts` takes every moment at which the session has spent
so far:

```json
{
  "host": "desk",
  "moments": [
    {
      "key": "msg_011Cge8ZoRhMyNdctMJv3o1S",
      "spent_ts": "2026-11-02T12:51:05.698Z",
      "model": "claude-opus-5-5",
      "subagent": null,
      "amounts": {"uncached_input": 2, "cache_write": 32623, "cache_read": 20679, "output": 141}
    }
  ]
}
```

`key` is the reporter's key for the moment. For Claude Code it is the
provider's message id, or the request id of a request that no transcript line
records. Either way it is unique across sessions, and a report names each key
once. An amount is a finite number, zero or more, and a moment names at least
one kind.

Each moment that the report names is upserted on its key, and each of its
amounts on the key and kind. A row is written only when something that the
report carries for it differs from what slate holds. Each moment that the
report omits is deleted with its amounts. So is each kind that a reported
moment no longer names. So a reporter sends the whole session each time and
counts nothing twice. A report naming exactly what slate holds writes nothing
and warns `usage_unchanged`.

A report replaces only one it read at least as far as. A reporter reads a
session's moments oldest first, so a report that stops short of slate's newest
is an earlier read, or one that came back empty or cut. slate compares the
report's newest moment with the newest that it holds for the session. When the
report's is older, or the report names none, it changes nothing and warns
`usage_stale` with both times. An amount never shrinks either, so a read that
caught a message mid-write keeps the figure slate holds.

- **The comparison spans every thread.** A subagent's request reaches the
  warehouse on the session's own thread, and moves to its subagent once its
  transcript line merges. A comparison per thread would refuse every report
  after the move, until the session's own thread spent again.
- **A `<synthetic>` moment counts in no comparison.** Claude Code writes one for
  an API error or a limit notice, with no tokens. The transcript hook reported
  them, and the warehouse drops them, so a hook-written one would hold a session
  stale for good. The next report deletes it like any moment it omits.

The session's row is locked while a report replaces its moments. Two reports
of one session then apply one after the other, and whichever read less changes
nothing.

The write takes amounts, never a transcript, so any reporter sends them the
same way. `slate sessions report <session> --file <report.json>` sends one, and
reads stdin where `--file` is `-` or absent. `GET /sessions/{id}` reads the session back: its moment count as
`message_count`, and its amounts in all, in each span, and outside every
worklog. A worklog's read sums its spans', and `slate worklogs show` prints that
line. A sum over no reported moment is null, never zero, so a span nobody
reported for never reads as having spent nothing. The part outside every
worklog is a sum once the session has reported any moment, and zero when every
one fell in a worklog. A session that works only inside worklogs is common, and
null there would say it never reported.

## fleet reports each Claude Code session from the warehouse, every minute

Claude Code writes a transcript line only for a turn of a thread: the
session's own, or a subagent's. Other requests call the model too:

- an automatic compaction
- a web fetch or a web search
- a session title, or an agent summary

Each of those reaches only Claude Code's telemetry export. The fleet's
warehouse merges the transcripts and that export by request id. So its
`gold.api_message_runs` holds every request.

Counting the transcript alone left most uncached input out. Worker session
`489ba989-cc6b-43fc-b559-2dc5b3ea390c`, read on 2026-12-26, shows it:

| Requests | Count | Uncached input |
| --- | --: | --: |
| its transcript's messages | 403 | 806 |
| its compactions, in no transcript line | 3 | 343,449 |

So fleet's job `slate-session-spend-apply` reports every session. Each minute,
it lists the sessions with a request in the warehouse in the last 15 minutes.
For each one, it reads every request and runs `slate sessions report <session>
--file -`. Each request is one moment:

| Moment field | From the request |
| --- | --- |
| `key` | its API message id, else its request id |
| `spent_ts` | `sent_at` |
| `model` | the model that answered |
| `subagent` | `agent_id`, and none on the session's own thread |
| `amounts` | `input_tokens` as `uncached_input`, `cache_creation_input_tokens` as `cache_write`, `cache_read_input_tokens` as `cache_read`, and `output_tokens` as `output` |

- **The key moves once a transcript line merges.** Before that, the request
  carries its request id. The job reports the whole session again each minute
  for 15 minutes after its last request. So every moment whose transcript line
  merges in that time ends under its message id, and the replace deletes the
  request id's moment.
- **The job reaches every session that the warehouse holds**: a desk's, a
  pod's, and one killed mid-turn. Nothing runs on the session's own box.
- **A session's amounts trail its requests by about a minute.**
- `fleet budget spend apply-to-slate --session <id>` reports one session by
  hand. `--since <time>` reports each session with a request since then.
- *Rejected:* a Claude Code hook that read the transcript at every turn and at
  the session's end. It counted no compaction and no web request. Once a
  session's process was killed, nothing reported it again. Session
  `2b4f6c18-ba56-4e73-becd-30a7197de93b` ran four hours past its last report.
- *Rejected:* the same hook reading the warehouse instead. Each turn reaches
  the warehouse seconds after it ends. So the session's last report would leave
  its last turn out for good.
