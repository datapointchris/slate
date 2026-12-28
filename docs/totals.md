# Totals

`slate totals` sums the work over one scope: how many worklogs, sessions,
messages and links of each kind it holds, and its amounts by kind. The API
serves it at `GET /api/v1/totals`, and `slate.records.read` reaches it.

Each count is named `<noun>_count`, as `message_count` is on a session's read,
because a plural noun in slate's JSON is a list. `link_counts` holds every link
kind, such as `commit`, `pull_request` and `landing`, zero where the scope
linked none. A new link kind appears in it with no change here.

## Every total is derived on read, and none is stored

Moments come from `cost_moments`, their amounts from `cost_amounts`, links
from `worklog_links`, and sessions and worklogs from `worklog_spans` and
`worklogs`. Each read sums those rows over
its scope. So a report that replaces a session's amounts, or a link added to a
worklog that ended, shows in the next read with nothing to recompute. The reads
over every span that score and forecast work sum `span_hour_amounts` instead,
the hourly rollup that triggers keep exact ([sessions.md](sessions.md)).

This is a rollup over a star schema, the shape from which a data warehouse
reports. `cost_moments`, `cost_amounts` and `worklog_links` are the fact
tables. Record, repo
and time are the dimensions, and each scope is a slice on them, as an OLAP
cube's slice is.

`work_totals` in `services/work_totals.py` computes it. A read that shows a
record's totals calls it rather than summing a second way.

## A scope names the worklogs a total reaches

| Scope | Reaches |
| --- | --- |
| an idea's number | its own worklogs |
| an issue's number | its own worklogs, and those of every issue under it, at any depth |
| an initiative's number | its own worklogs, every issue in it, and every issue under those |
| a pursuit's number | its own worklogs, each idea and initiative in it, and what each of those initiatives reaches |
| a worklog's name | that worklog |
| `repo` | the worklogs of the issues whose footprint reaches that repo; an empty name reaches the issues whose footprint reaches none |
| none | every worklog, and every moment no worklog held |

Named together, they narrow together. `slate totals 2072 --repo slate` is the
initiative's worklogs on slate's issues.

- **An issue reaches the issues under it.** A parent is work too large for one
  issue, split into children, so its work is its children's.
- **An initiative walks its issues' children too.** A child does not take its
  parent's initiative. Without the walk, an issue's total could exceed its
  initiative's. A child filed in another initiative then counts in both.
  Totals are groupings, never a partition, as an issue's total is also inside
  its initiative's.
- **An initiative's own worklogs hold the goes at the idea it came from.** A
  promotion keeps the number, and a fold moves the folded idea's worklogs onto
  the record that covers it.

Reach is not membership. An issue is in an initiative when its `initiative_id`
names it, which is what an initiative's counts by status and the queue read.
`services/record_reach.py` holds the wider set a record's work spans, so any
read that totals a record's work asks it.

## A repo's total is its issues' worklogs

A worklog counts toward every repo that its issue's footprint reaches
([issues.md](issues.md)).

- An issue can declare its repos when it is filed. A worklog on it then counts
  from its start, before it has committed anything.
- A footprint can reach several repos. Each worklog on that issue counts whole
  in every one of them, so the repos' totals can add up to more than the work.
- Linking a commit made in another repo adds that repo to the footprint. Every
  worklog on the issue then counts there too.
- An initiative's own worklogs and an idea's count in no repo.

*Rejected:* the worklogs whose links name the repo. A worklog that has not
committed yet would count nowhere.

## A window narrows each figure to what happened inside it

| Figure | Counted when |
| --- | --- |
| messages and amounts | the moment was spent inside the window |
| links of each kind | the link was made inside the window |
| sessions | the session was in one of the scope's worklogs while the window was open, or spent a counted amount |
| worklogs | the worklog was under way during the window, or took a link inside it |

A window is half open, as every bounded read is. `since` is the first instant
inside it, and `until` the first instant past it. A moment falls on one side of
every edge, so an edge that cuts a span splits the span's amounts exactly. A
span or worklog whose claim ran out stopped where the claim did, though no
write has ended it.

A link counts once per ref within a kind. A pull request two goes at one issue
both linked is one pull request.

## A session counts where it worked or what it spent

One rule covers every scope. A session counts when it was in one of the
scope's worklogs during the window, or spent an amount the total counts.

- For a record, that is the sessions that joined any of its worklogs.
- For a window with no other scope, it is the sessions in any worklog then,
  and the sessions with a moment in the window outside every worklog.

A session in a worklog that never reported what it spent still counts, because
it worked there.

## A total naming no record, worklog or repo counts time outside every worklog

A moment that no span held belongs to its session alone
([sessions.md](sessions.md)). A total that names none of the three counts it,
and `amounts_outside_worklogs` is that part of `amounts`. Where any moment in
the window was reported, that part is a sum, zero when every one fell in a
worklog. A total naming any of the three reaches only worklogs, so that field
is null there, and the scope says why.

## Amounts are summed by kind, and split by model and by step

Each amount names a kind that a session reported ([sessions.md](sessions.md)),
and nothing sums across kinds. `amounts` is `{kind: number}`, null while no
moment in the scope was reported, never empty. `tokens_by_model` gives each
model's messages and amounts. A kind's price differs by model, so a reader
pricing a total by model needs the split.

`message_count` counts a group's rows in `cost_moments`, so a moment counts
once whatever kinds it reported.

`by_step` splits the work by the step each worklog names
([worklogs.md](worklogs.md)). It shows whether a step, such as a design
review, was worth what it spent. Each row holds `step`, `worklog_count`,
`session_count`, `message_count` and `amounts`, and the rows come in
the order shape, design, preflight, build, retro. Worklogs that name no step
come last, with a null `step`, which `slate totals` prints as `none`.

- **A row counts the moments that a worklog at that step held.** A moment
  outside every worklog counts in `amounts_outside_worklogs` instead. So the
  rows' amounts and that figure sum to `amounts` in every scope.
- **Its worklogs and sessions follow the rules above**, narrowed to the step.
  A session that worked in two steps counts in both rows, so the rows'
  sessions need not sum to `session_count`. The rows' worklogs do sum to
  `worklog_count`, because a worklog names one step.
- **A row's `amounts` is null while none of its moments was reported**, as
  `amounts` is, so a step whose sessions never reported reads as unknown rather
  than free.

```text
By step (2):
  design  1 worklog   1 session   212 messages    310 uncached input · 1,204,532 cache write · …
  build   4 worklogs  6 sessions  2,014 messages  2,881 uncached input · 9,880,120 cache write · …
```

`slate totals --json` prints the API's answer, so it carries every figure the
text prints.
