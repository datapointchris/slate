# Weights, estimates and scores

slate scores each open slot by what having it done is worth per week, over
what it has left to cost. That is Reinertsen's cost of delay divided by
duration (CD3), as SAFe's WSJF uses it. Three parts feed a score:

- **The weights in force**: the unit that every cost and benefit counts in,
  each reported kind's weight into one cost, and each score factor's weight
- **A cost estimate on each record**: p10, p50 and p90, drawn from completed
  records like it
- **A judged benefit**: an amount per week in the cost unit, with its reason

The score sums weighted log2 factors, as Slurm's multifactor priority sums its
factors. `slate show <n>` prints each factor with its weight, as `sprio` prints
a job's. Each upkeep pass's `finish` writes the placed score of every slot
that moved. [upkeep.md](upkeep.md) describes the pass. `slate next` still
orders by priority, and reads no score.

```text
weights file ──PUT /weights──▶ applied_weights (one row per file, newest in force)
                                   │ unit, kinds                │ score weights
record created ──commit──▶ record_estimates ──p50, p90──▶ record_scores.score_of ◀── benefit_per_week
                                                              │
                                    upkeep finish ──place──▶ records.placed_score
```

## The newest weights row is in force over every earlier row

A weights file is YAML or JSON. `slate weights schema` prints the JSON Schema
that it matches, `cli/internal/cli/weights.schema.json`. The API checks the
same shape, as `WeightsFile` in `schemas/weights.py`, and a 422 names each
field that it refused.

```yaml
cost:
  unit: input-token-equivalents
  basis: Published API prices relative to uncached input, as of 2026-11
  kinds:
    uncached_input: 1.0
    cache_write: 1.25
    cache_read: 0.1
    output: 5.0
score:
  delay_cost_over_cost: 1.0
  focus: 0.5
  age: 0.1
  replace_threshold: 1.0
```

- **`cost.unit`** names what every cost and benefit counts in.
- **`cost.basis`** says why the weights are what they are, for whoever reads
  them later. It is required.
- **`cost.kinds`** weighs each reported kind into one cost. Each key is
  lowercase with underscores. Each weight is 0 or more.
- **`score`** holds each factor's weight and `replace_threshold`. Each may be
  omitted, and the defaults are the values above.

`slate weights set --file <path>` sends the file's bytes as they are, as
`PUT /weights`. The row stores the sha256 of those UTF-8 bytes as `digest`, so
it equals `sha256sum` of the file. To keep a deployment on its file, a job
compares that digest with `slate weights show --json`. It applies the file
only where the two differ.

- **Each set writes a new row.** Every earlier row stays, and `slate weights
  list` reads them, newest first.
- **When the digest matches the row in force, the set writes nothing.** It
  warns `weights_unchanged`, so a retried PUT writes no second row.
- **When the file moves the unit, the set warns `cost_unit_changed`.** Each
  judged benefit keeps the unit of its judgment. Nothing converts it.
- **With no row applied, slate's defaults are in force**: unit `units`, one kind
  `units` at weight 1, and the score weights above. `weights show` prints them
  with `defaults: true`, `id: null` and `digest: null`.

`slate weights show --json` prints the shape that `weights-show.schema.json`
describes:

```json
{"id": 1, "defaults": false, "applied_ts": "2026-11-30T21:04:11Z", "applied_by": "maintainer",
 "digest": "1062d398…75e6", "unit": "input-token-equivalents", "basis": "…",
 "kinds": {"uncached_input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0},
 "score": {"delay_cost_over_cost": 1.0, "focus": 0.5, "age": 0.1, "replace_threshold": 1.0}}
```

The weights are rows rather than an environment variable. Each deployment
applies them as data, as it sets a focus. Changing them needs no release.
Each row's insert writes an audit row like any other write. Applying a file
places no slot. `pending` counts the new row as a change, so the next upkeep
pass's `finish` places each slot that the file moved past the threshold.

## Each estimate is the p10, p50 and p90 of the nearest completed records

`services/estimates.py` writes the estimate. For each completed record, slate
sums the amount of each declared kind spent in its worklogs. It adds the
worklogs of every record that its work reaches. The amounts come from each
message's tokens:

| Declared kind | Reads |
| --- | --- |
| `uncached_input` | `message_tokens.uncached_input_tokens` |
| `cache_write` | `message_tokens.cache_write_tokens` |
| `cache_read` | `message_tokens.cache_read_tokens` |
| `output` | `message_tokens.output_tokens` |
| any other | nothing yet |

The defaults declare one kind, `units`, and no column feeds it. So under the
defaults, no completed record has a recorded cost. Every estimate then reads
`too little history` until a file declaring token kinds is applied.

The reference class is the completed records of the same kind. For an idea, it
is the completed records promoted from one. Each candidate's distance from the
record adds:

- 1 for another type, and 1 for another repo
- 0.5 where one is in an initiative and the other is not
- 0.5 times the log2 of the ratio of their description lengths
- 0.5 times the log2 of the ratio of the paths each names

The `NEAREST` (20) closest stand behind the estimate. The cost and each kind
get deciles from `statistics.quantiles(n=10, method='inclusive')`, and the
estimate keeps the first, fifth and ninth. Under `TOO_LITTLE_HISTORY` (5)
records, it keeps their count and no percentiles. `slate show` then prints
`too little history: <count> records like it`.

- **The first estimate is written as the transaction creating the record
  commits.** The writer is a `before_commit` listener. So every path that
  creates a record gets one.
- **The first estimate stays.** A promotion writes a later one beside it, for
  the record's new kind. `slate show` prints the first, then the latest where
  there are several.
- **Budget admission and a worker's brief never read the estimate.** Planning
  reads it: preflight, retro and the planning views.

## Each score is three weighted log2 factors

`services/record_scores.py` derives every score on read. Only `placed_score`
is stored.

| Factor | Value | Log2 of it reads |
| --- | --- | --- |
| `delay_cost_over_cost` | benefit per week ÷ cost left, floored at 2^-10 | 0 where it pays back in a week, −1 in two |
| `focus` | the mean of `2^(-usage/share)` over the pursuits it reaches | 0 under no focus, −1 where it reaches no pursuit with a share |
| `age` | 1 + weeks since it was created | 0 when new, 2 at three weeks |

The score is `Σ weight × log2(value)`, with each weight from the weights in
force. [focus.md](focus.md) says how usage and share are read.

The cost left is the p50 less what the record spent, in the weights in force.
Where the estimate counted in other kinds, slate weighs it again from its
kinds.

### The decision table

Each row is a case in `tests/services/test_record_scores.py`. Each score is
finite.

| Benefit | Estimate p50, p90 | Spent | Cost | Band | Note |
| --- | --- | --- | --- | --- | --- |
| 2 | 2, 4 | 0 | 2 | week | its estimate less what it spent |
| 1 | 4, 8 | 0 | 4 | month | its estimate less what it spent |
| 1 | 13, 20 | 0 | 13 | quarter | its estimate less what it spent |
| 1 | 14, 20 | 0 | 14 | longer | its estimate less what it spent |
| 0 | 2, 4 | 0 | 2 | no_benefit | the reason judged |
| 1 | none; open issues' median 3, 6 | 1 | 2 | month | the median of open issues stands in |
| 3 | none anywhere | 50 | 1 | week | no estimate, benefit alone orders it |
| 1 | 10, 40 | 12 | 4 | month | past its median estimate |
| 1 | 0, 0 | 5 | 1e-9 | week | past its median estimate |
| none | any | any | none | unscored | no benefit judged yet |

The bands are weeks to pay back, `cost ÷ benefit`:

- **`week`**: 1 or fewer
- **`month`**: 52/12 or fewer
- **`quarter`**: 13 or fewer
- **`longer`**: more than 13

The five edge cases:

- **No benefit judged**: unscored. It has no score and sorts after every
  scored slot.
- **Benefit 0**: the rate sits at its floor, 2^-10. It sorts below every
  payback faster than 1024 weeks, and ties with a slower one.
- **No estimate, while open records of its kind have one**: the median of their
  p50s and the median of their p90s stand in.
- **No estimate anywhere**: cost 1, so benefit alone orders it.
- **Spent past its p50**: the cost left is a tenth of its p90, and never below
  1e-9. That keeps the score of a record past its median finite. `slate next`
  never fails on one.

### Each active initiative is one slot, and each blocker takes what waits on it

- **An active initiative is one slot.** Its cost is its open issues' costs
  left.
- **An issue in an active initiative takes the initiative's score**, unless its
  own is higher. It is not a slot of its own, so it is never listed as
  unscored.
- **A blocker takes the highest score among what waits on it, at any depth.**
  That is priority inheritance, as `services/issue_readiness.py` inherits
  priority.

The effective score is the higher of these. Its `inherited_from` names the
record that the score came from. A closed record, and an issue in a someday
initiative, have no score.

## Upkeep places a slot again only when its score moves past `replace_threshold`

An upkeep pass's `finish` writes `placed_score` and `placed_ts` on each slot
whose effective score moved more than `replace_threshold` from where it was
placed. It also places each slot that gains or loses a score. The threshold is
in log2 units, so 1.0 places a slot again once its payback rate doubles or
halves. That hysteresis keeps a small change in usage or age from moving the
order on every pass.

- The placement is stamped with the pass. In the summary, `placed` lists
  each slot with `placed_from` and `placed_at`. One `placed` line counts them.
- `undo` leaves placements alone, because the next finish would place the
  slot again.
- A placement or a judgment alone settles no finding, because it says nothing
  about what the finding names.

## Each benefit is judged on its own route, under `slate.records.judge`

`PUT /records/{number}/benefit` takes `benefit_per_week` and `reason`. The CLI
sends it from the edits of an issue, an initiative and an idea:

```bash
slate issues edit 412 --benefit-per-week 2 --benefit-reason "Every sync after it starts clean"
slate initiatives edit 398 --priority high --benefit-per-week 40000 --benefit-reason "…"
slate ideas edit 1860 --benefit-per-week 0 --benefit-reason "The schedule already covers it"
```

- **The two flags go together.** The benefit is 0 or more per week. The reason
  cannot be empty. Each new judgment replaces the last.
- **When an edit also changes other fields, the CLI writes them first**, then
  the judgment. `--json` adds the judgment's answer under `benefit`.
- **A judgment alone asks a service grant for `slate.records.judge`.** It adds
  `slate.records.read` where the record is named other than by its number,
  because the route takes a number.
- **`ideas edit` stays a person's verb for every other field.** No scope
  reaches an idea's title or description.
- **A fold carries the benefit only where the target has none**, and warns
  `benefit_carried`.

The scope's grant is its own, per the rule that a service scope covers one
noun's writes. `slate.weights.write` reaches `PUT /weights` alone.
`slate.records.read` reaches `GET /weights` and `GET /weights/history`. It also
reaches each record's score and estimate on `GET /records/{number}`.
