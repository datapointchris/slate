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
its kind's weight, summed, in the weights' unit. Focus usage is such a cost
([focus.md](focus.md)). Every other read carries the amounts by kind and never
sums across kinds.

A kind the weights leave out counts at weight 0. slate keeps it rather than
refusing the report, because a reporter can start spending a kind before
anyone declares it.

- A report carrying such a kind warns `kinds_undeclared`.
- Applying weights that leave out a reported kind warns the same.
- `GET /weights` lists each under `undeclared_kinds`, with its amount in all.
  `slate weights show` prints them at weight 0.

## A session's spending is stored as moments, each with its amounts by kind

`cost_moments` holds one row per moment that a session reported. Each row
holds when it was spent, its model, the subagent whose transcript held it, and
the worklog span that held the session then. `cost_amounts` holds one row per
moment and kind that it spent there, with the amount. A moment's key is the
reporter's own, and an amount's is that key and the kind. Neither has a
surrogate, because each row mirrors what the reporter already names. For
Claude Code a moment is one model message. Deleting a moment deletes its
amounts.

Claude Code can continue a session under a new id. The new transcript repeats
the parent's messages, with their ids. So the session that reports a key first
holds it. The moment's key is unique, so the table holds that rule. A later
report naming the key changes neither the moment nor its amounts, and warns
`moments_held_by_another_session`. Each moment then counts once.

A moment is the grain at which any window can split. A seven-day window, or one
day in any time zone, may cut through a span. A moment falls on one side of
every edge. Any sum, over any grouping or window, reads these same rows. A
count of moments counts `cost_moments` rows, whatever kinds each reported.
`slate totals` sums them over any record, worklog, repo or window
([totals.md](totals.md)).

- *Rejected:* one table, with the moment's columns on each kind's row. Only
  code kept a key with its first session there. A count of moments had to count
  distinct keys, or assume that every moment reports the same kinds.
- *Rejected:* one row per span with its sums. A window whose edge cuts the
  span would need the sum split by time, which the row cannot give.
- *Rejected:* one column per token kind. A kind beyond the four would need a
  migration, and weights could not price it.
- *Rejected:* the audit trail on these rows. A report replaces a session's
  rows wholesale, and the transcript is already their record. Each report that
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
provider's message id, or where the message was read when it has none. Either
way it is unique across sessions, and a report names each key once. An amount
is a finite number, zero or more, and a moment names at least one kind.

Each moment that the report names is upserted on its key, and each of its
amounts on the key and kind. A row is written only when something that the
report carries for it differs from what slate holds. Each moment that the
report omits is deleted with its amounts. So is each kind that a reported
moment no longer names. So a session resumed under its own id reports its
whole transcript again and counts nothing twice. A report naming exactly what slate holds writes nothing and warns
`usage_unchanged`.

A report replaces only one it read at least as far as. A transcript only
grows, so a report that read less is an earlier read, or one that came back
empty or cut. Its newest moment from the session's own transcript must be no
older than the newest slate holds from it, and the same holds for each
subagent's transcript slate holds moments from. A report that falls short in
any of them changes nothing, and warns `usage_stale` naming each one. An
amount never shrinks either, so a read that caught a message mid-write keeps
the figure slate holds.

The session's row is locked while a report replaces its moments. Two reports
of one session, such as a turn's and the session's last, then apply one after
the other, and whichever read less changes nothing.

`PUT /sessions/{id}/usage` takes the same report from a CLI released before
amounts, as `messages` that each carry `written_ts` and `tokens`. It writes
`message_tokens`, and a trigger copies each row into one moment and its four
kinds, so both routes feed the same reads. The trigger leaves alone a
key that another session holds. `slate sessions report` sends to `/usage` only
where the API answers `/amounts` as no route.

The write takes amounts, never a transcript, so any agent reports its own the
same way. `GET /sessions/{id}` reads the session back: its moment count as
`message_count`, and its amounts in all, in each span, and outside every
worklog. Beside each sum of amounts, `tokens` carries the four token kinds among
them. A worklog's read sums its spans', and `slate worklogs show` prints that
line. A sum over no reported moment is null, never zero, so a span nobody
reported for never reads as having spent nothing. The part outside every
worklog is a sum once the session has reported any moment, and zero when every
one fell in a worklog. A session that works only inside worklogs is common, and
null there would say it never reported.

## `slate sessions report` counts each message in a Claude Code transcript once

Claude Code writes a session to `<project>/<session>.jsonl`. It writes one
line per content block of a message, and each line repeats the whole message's
`usage`. So the report keys each message by `message.id`, and takes the line
with the most output as its final figure. A message with no id is keyed by its
file and line. A line that does not parse is passed over, because a running
session's last line can be cut short.

A subagent's tokens are the session's spend. Claude Code writes each subagent
to `agent-<id>.jsonl` under `<project>/<session>/subagents/`. An older Claude
Code wrote it flat beside the session as `<project>/agent-<id>.jsonl`, which
names no session. So a flat one counts only where the session's own
transcript names the subagent's id in a tool result's `agentId`.

The report sends each message's four token kinds as one moment's amounts,
zero included.

`usage.iterations` lists each model call behind a message. The report reads
the top-level `usage`, never the iterations. In Claude Code 2.1.316's
transcripts, each message held one iteration equal to the top level.

## A Claude Code hook reports at every turn and at the session's end

Add this to `~/.claude/settings.json` to report every session on the machine,
or to a repository's `.claude/settings.json` for that repository alone:

```json
{
  "hooks": {
    "SessionEnd": [
      {"hooks": [{"type": "command", "command": "slate sessions report >/dev/null", "timeout": 30}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "command": "slate sessions report >/dev/null", "async": true}]}
    ]
  }
}
```

Claude Code hands a hook its event as JSON on stdin, and the report reads
`session_id` and `transcript_path` from it.

- **SessionEnd gives the final count.** Claude Code 2.1.316 ran it when the
  session exited, when its terminal closed, and when its tmux pane was killed,
  idle or mid-tool. A hook still running after the hangup finished. Its
  default hook budget was 1.5 seconds, too short for a token refresh and the
  request, so `timeout: 30` raises it.
- **Stop keeps a long session's count current.** Nothing runs when the agent
  is killed with SIGKILL or its machine goes down. So a report after each turn
  keeps what slate holds no more than a turn behind. `async` keeps the turn
  from waiting on it. The transcript may not hold a turn's last message when
  Stop fires, so that message arrives with the next report.
- **`>/dev/null` drops the summary line**, which a hook has no reader for.
  Warnings and errors go to stderr.

Run by hand, `slate sessions report --transcript <path>` reports the session
whose id names the file.

In a container, the agent's settings carry the same block. The agent
authenticates as a service client. Register that client for the scopes that
`slate sessions report --help` and `slate sessions show --help` name under
`Service scopes:`. A report names no actor, so where it changes the session,
the audit row names the client.
