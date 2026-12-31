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
that moved. [upkeep.md](upkeep.md) describes the pass.

```text
weights file ──PUT /weights──▶ applied_weights (one row per file, newest in force)
                                   │ unit, kinds                │ score weights
record created ──commit──▶ record_estimates ──p50, p90──▶ record_scores.score_of ◀── benefit_per_week
                                                              │
                                    upkeep finish ──place──▶ records.placed_score
```

## The newest weights row is in force over every earlier row

A weights file is YAML or JSON. The API checks it against `WeightsFile` in
`schemas/weights.py`, and a 422 names each field that it refused. `slate
weights schema` prints `cli/internal/cli/weights.schema.json`, the JSON Schema
generated from that model. `tests/api/test_cli_schemas.py` writes it, and
writes `weights-show.schema.json` from `WeightsInForce`. The test fails while either
committed file differs from its model. So the CLI publishes the schema that the
API checks.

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
- **`cost.kinds`** weighs each reported kind into one cost, and holds at least
  one. Each key is lowercase with underscores. Each weight is a finite number,
  0 or more. A kind that sessions report and the file leaves out counts at
  weight 0. Applying such a file warns `kinds_undeclared`, and `GET /weights`
  lists each such kind under `undeclared_kinds` with its amount in all.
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
- **Two sets at once take turns.** Each takes a transaction-scoped advisory
  lock before it reads the row in force. So the second compares its digest
  with the first one's row.
- **When the file moves the unit, the set warns `cost_unit_changed`.** A move
  away from the defaults' `units` warns too. Each judged benefit records the
  unit in force when it was judged, and nothing converts it. A benefit in
  another unit leaves its slot unscored until it is judged again.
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
places no slot. `slate upkeep pending` counts the new row under `rescorings`.
A runner then opens a pass and finishes it with no agent between. That
`finish` places each slot that the file moved past the threshold.

## Each estimate is the p10, p50 and p90 of the nearest completed records, and an initiative's from preflight on sums its issues'

`services/estimates.py` writes the estimate. For each completed record, slate
sums the amount of each declared kind spent in its worklogs. It adds the
worklogs of every record that its work reaches. The amounts are the
`cost_amounts` rows of that kind ([sessions.md](sessions.md)). A Claude Code
session reports `uncached_input`, `cache_write`, `cache_read` and `output`.

The defaults declare one kind, `units`, and no session reports it. So under the
defaults, no completed record has a recorded cost. Every estimate then reads
`too little history` until a file declaring reported kinds is applied.

The reference class is the completed records of the same kind. An idea has no
work of its own kind to draw from, so its class follows its judged size: how
many issues its work would take once planned, one per session's change.

- **Sized at one issue**, it draws from the completed issues in no initiative,
  where its promotion to an issue would land. Distance is the description
  length ratio alone, because an idea has no type, repo or paths.
- **Sized at more**, it draws from the completed initiatives, nearest first by
  the log2 of the ratio of their issue counts, the newest first on a tie. An
  initiative's count leaves out its canceled issues and its decisions.
- **Never sized**, it draws from the completed records promoted from an idea.

`PUT /ideas/{id}/size` judges the size, under `slate.records.judge`, as the
section on judging a benefit below says. A size judged from an older
description keeps pricing the idea until an upkeep pass judges it again, as
[upkeep.md](upkeep.md) says. Each candidate's distance from the
record adds one weight for each way they differ. For an issue, the weights
and `nearest` are the set in force: the newest that a fit wrote, as the next
section says, or else the code's constants in `services/estimates.py`. A fit
scores only issues, so an initiative or an idea always draws with the code's
constants. `ISSUE_DIFFERENCES` and `SIZE_RATIOS` in that file declare each
difference and size once, and both the estimate and the fit read them. The
code's constants are these:

- `OTHER_TYPE` 1 for another type, and `OTHER_REPO` 1 for another repo
- `OTHER_LANDING` 1 where two issues land differently.
  `services/issue_landing.py` reads an issue's last `Lands:` line. Every issue
  read serves what it reads as `status.landing`. The kinds are `main`,
  `pull-request-with-round`, `pull-request`, `no-commit` and `unknown`. An
  issue with no line reads `unknown`, and so does a line that names none of
  the others.
- `OTHER_MEMBERSHIP` 0.5 where one is in an initiative and the other is not
- `LENGTH_RATIO` 0.5 times the log2 of the ratio of their description lengths
- `PATHS_RATIO` 0.5 times the log2 of the ratio of the paths each names

The closest stand behind the estimate, as many as `nearest` allows, which is
`NEAREST`, 20, in the code. The estimate names the set it drew with as
`params_id`, null for the code's constants. An initiative's estimate summed
from its issues names the set they drew with. The cost and each kind get deciles from
`statistics.quantiles(n=10, method='inclusive')`, and the estimate keeps the
first, fifth and ninth. With fewer records than `TOO_LITTLE_HISTORY` in
`models/estimate.py`, it keeps their count and no percentiles. `slate show`
then prints `too little history: <count> records like it`.

- **The first estimate is written as the transaction creating the record
  commits.** The writer is a `before_commit` listener. So every path that
  creates a record gets one.
- **A failed estimate costs only the estimate.** The listener writes it in a
  savepoint and logs `records_estimate_failed`. The record's create still
  commits, with no estimate, as a record from before estimates has none.
- **A record created before the listener gains its first estimate at an
  upkeep pass's finish.** So does an open record whose estimate failed. The
  finish writes each, up to `FIRST_ESTIMATES_PER_FINISH`, before it places
  the slots, so the placement reads them. That first estimate was written
  after the record's work began. The same finish estimates again each open
  issue whose latest estimate lacks its session percentiles, as one written
  before slate recorded them does. It also estimates again each open issue
  whose latest estimate drew on half as many records holding `compactions` as
  the history holds now. The estimate keeps that count as
  `history_records_with_compactions`. So a backfill of compactions draws every
  open issue again, and steady growth draws one again each time the count
  doubles.
- **One finish draws at most `FIRST_ESTIMATES_PER_FINISH` estimates, newest
  first, and the next finishes draw the rest.** An estimate takes about 50 ms,
  so 200 keep the finish near 10 s, under the slate CLI's 30 s request
  timeout. On 2026-12-30 a backfill made one finish draw 1,241 estimates in
  65.8 s, by slate's `request_completed` log line. The CLI gave up first.
- **Each kind keeps a second set of percentiles, of each record's largest
  single session.** `session_p10`, `session_p50` and `session_p90` are the
  deciles of the largest worklog span across everything each record's work
  reaches. `FitsOneSession` reads the `compactions` kind's `session_p50`,
  because a whole life sums review rounds and fixes. So the whole life tracks
  how an issue lands rather than what one session spends. The measurement
  covered 2,618 issues completed in the 60 days to 2026-12-30. Those that
  landed through a pull request read a median of 76.8M cache read over their
  whole life. Their largest session read a median of 61.7M. An initiative's
  estimate leaves the session percentiles null.
- **An estimate draws a counted kind only from the records that its reporter
  measured.** A session reports `compactions` only once its reporter counts
  them, so a record whose work began earlier may have compacted unreported.
  `Counted` in `services/estimates.py` takes the first UTC hour that any
  record's work reported the kind. A record whose work reported nothing before
  that hour is measured, so a missing amount on it is a real zero. The kind's
  percentiles are drawn from the measured records nearest the issue. Under
  `TOO_LITTLE_HISTORY` of them, the estimate holds no row for the kind.
- **An issue's estimate also keeps the `compactions` session p50 of each of
  its two halves**, as `compactions_session_p50_of_halves`. `halves` in
  `services/estimates.py` drafts them. Each half keeps the issue's type,
  repos, landing and initiative, with half its description length and half
  its paths. Each half draws its own nearest measured records. The column is
  null where either half has fewer than `TOO_LITTLE_HISTORY` of them.
- **The first estimate stays.** A promotion writes a later one beside it, for
  the record's new kind.
- **An edit that changes a column an open issue's likeness reads writes a
  later estimate.** `LIKENESS_COLUMNS` in `services/estimates.py` derives
  those columns from the select that `likenesses` runs, so a column the
  likeness gains joins the trigger with it. The description is one of them,
  and it holds the `Lands:` line that says how the issue lands. A reopen
  writes one too, because the issue may have changed while it was closed.
  The same listener writes it, in a savepoint, and logs
  `records_estimate_failed` where it fails, so the edit still commits.
- **A title edit, any other status change, or a commit linked to the issue's
  worklog writes no estimate.** A summed step on the issue's initiative
  estimates it again, as the next items say, and so does an upkeep finish
  where it holds none.
- **slate estimates an initiative again whenever a worklog opens with a step
  on it, and marks the estimate with that step.** It does so whatever opened
  the worklog. A move back writes one too. When a worklog opens the step that
  the latest estimate already carries, slate writes none. The same listener
  writes it, in a savepoint, and logs `step_estimate_failed` where it fails.
- **At shape and design, the estimate is drawn from the nearest completed
  initiatives.** Their issues are not drafted yet.
- **From preflight on, the estimate adds two parts, so it covers what a
  nearest-neighbor estimate covers.** Each kind's p10, p50 and p90 add up
  across the parts, and the cost's do the same.
  - One part is each root issue's estimate. slate writes each one again
    first, as a later estimate of the issue. The estimate names those issues
    in `summed_issues`.
  - The other part is the initiative's own steps: the sessions in its own
    worklogs, rather than in its issues'. The nearest completed initiatives
    stand behind it, each counting only what its own worklogs spent. Their
    numbers stay in `like_numbers`, and their counts in each kind's
    `records_with_it`.
  - Only root issues are summed. An issue's recorded cost reaches every issue
    under it, so a child under a summed parent would count twice.
  - Decision issues are left out, because one spends nothing of its own.
    Canceled issues are left out as unplanned work.
  - An issue with too little history adds nothing. Where no issue is left to
    sum, or the own steps have too little history, the estimate is drawn whole
    from the nearest completed initiatives.
- **No step estimate draws on the initiative's own work.** slate leaves every
  record that the initiative reaches out of each reference class. By retro its
  issues are completed and sit nearest each other. Without that rule, the
  retro's estimate would already hold the build's spend.
- **`slate show` prints the first estimate, then the latest where there are
  several.** Where any estimate carries a step, a table under them lists every
  estimate, one line each: its step, kind, time, cost p50 and what it was drawn
  from. `--json` serves the same list as `series`.
- **An estimate orders work, and is never a budget.** The score reads the
  latest, and `GET /records/{number}` serves every one for `slate show`.

## A weekly fit sets the distance weights and `nearest` by a walk-forward backtest over completed issues

`services/estimate_fit.py` fits the six weights and `nearest`. The pattern is
walk-forward validation, as Prophet's `cross_validation` and scikit-learn's
`TimeSeriesSplit` run it. The fit is a k-nearest-neighbors hyperparameter
search: k is `nearest`, and the six weights are the metric.

- **Each target is a completed issue that closed in the last 90 days**
  (`FIT_WINDOW`), up to the latest 1,000 (`FIT_TARGETS`). Its history is every
  completed issue that closed before it was filed, which is when its first
  estimate was drawn. So the score never sees an issue that the estimate could
  not have seen, such as a sibling closed while the target was worked. Only
  issues are scored, because six of the seven constants weigh a difference
  between two issues. An issue with no close time is neither a target nor
  history. A target needs `TOO_LITTLE_HISTORY` issues in its history, and a
  recorded cost.
- **A set's score is its error, then its coverage.** The error is the median
  of |ln(p50 / spent)| over the targets, where `spent` is the weighted cost
  under the weights in force. An error of 0.69 is a factor of two. The
  coverage is the share of targets whose cost fell between p10 and p90. Lower
  error wins, and higher coverage breaks a tie.
- **The search is coordinate descent from the set in force.** It tries each
  constant's candidates while holding the others, keeps the best, and repeats
  for up to six rounds while a round still moves one. A weight's candidates are
  0, 0.25, 0.5, 1, 2 and 4, and `nearest`'s are 5, 10, 20, 40 and 80. A
  constant moves only on a strictly better score, and a tie keeps the value
  nearest the one held. So a fitted set never scores worse over its window
  than the set it replaces. A full grid of 233,280 sets was rejected as far
  too slow.
- **Each pair of issues is scored in numpy arrays, built once per fit.** The
  arrays hold one bit for each of `ISSUE_DIFFERENCES` and one log2 size for
  each of `SIZE_RATIOS`, so a new difference reaches the fit as it reaches the
  estimate. Over a synthetic history of 4,475 completed issues on one 8-core
  desk at load average 11, on 2026-12-30, the arrays built in 1.2 s, and the
  search converged in 4.9 s over 1,000 targets, scoring 49 sets. Over all
  4,077 targets with enough history it took 9.3 s, scoring 54, and its arrays
  peaked at 28 MiB.
- **The search stops 20 s after its request began** (`ANSWER_WITHIN_SECONDS`),
  because the CLI gives one request 30 s. A search cut short keeps its best set
  so far and warns `estimate_fit_cut_short`, and the next fit goes on from it.
- **Each fit is an `estimate_params` row, and the newest is in force.** It
  keeps the set, its window, its target count, its error and coverage, the set
  it replaced and that set's score over the same targets, the sets scored, the
  seconds, and whether the search converged. Its `weights_id` names the
  weights file that weighed what each issue spent, null for slate's defaults.
  So two rows' errors compare only where they share it. With no row, the
  code's constants hold. A fit that finds no target writes no row and warns
  `estimate_params_unscored`.
- **An upkeep finish fits once the newest set is 7 days old** (`FIT_EVERY`),
  where none exists, or where the weights file in force is not the one the
  newest set was scored under. It fits after the finish commits, in a
  transaction of its own, under the runner's `slate.upkeep.run`. Its summary's
  `estimate fit` line says how the fit ended. A fit that raises is rolled back,
  logged and warned
  `estimate_fit_failed`, and the finish still answers 200.
  `slate upkeep finish` prints each warning on stderr. A finish that leaves
  under 5 s of search (`LEAST_SEARCH_SECONDS`) leaves the fit to the next
  finish, and its line says so.
- **`slate estimate-params fit` runs a fit from a person's login**, through
  `POST /estimate-params/fit`, which no service scope reaches. The weekly fit
  reaches the same code only through the finish. It prints the
  new set beside the one it replaced, with both scores.
  `slate estimate-params show` reads the set in force from
  `GET /estimate-params`, and `slate estimate-params list` every set, newest
  first, from `GET /estimate-params/history`. Both reads are in
  `slate.records.read`.
- **`TOO_LITTLE_HISTORY` stays a constant**, and so does the `NEAREST` that
  `services/step_recommendations.py` keeps for its own history.

## The size gate prices an issue whole against its two halves, at cost rates the warehouse measures

A worker's session re-reads the code at each compaction. Splitting an issue
saves compactions and costs one more session's start, and a second review
round where the issue lands through one. Neither side always wins. So
`FitsOneSession` compares the two prices, and no setting holds a threshold.

```text
slate cost-rates set ──PUT /cost-rates──▶ cost_rates (one row per event and run kind)
                                              │ p50 by kind
latest estimate ──compactions session_p50, each half's p50──▶ price ──▶ FitsOneSession
initiative's open issues ──each grouping, drawn from the history──▶ price ──▶ GET /initiatives/{n}/scenarios
```

`price` in `services/issue_groupings.py` adds the parts that a grouping
changes:

```python
price = session_start.p50 + compactions_p50 * compaction.p50 + review_round.p50  # the round only for pull-request-with-round
cost = weighted_cost(price, weights_in_force.kinds)
```

- **The work itself stays out of a price.** The same work lands however the
  issues are grouped, and the largest session's amounts already hold its start
  and its compactions. No estimate holds a draft's lines, so every round prices
  alike.
- **`FitsOneSession` reads `False` only where the two halves price below the
  whole**, as `SplitPricesBelowWhole`. Otherwise it reads `True`, as
  `WholePricesBelowSplit`. The whole reads the estimate's `compactions`
  `session_p50`, and each half the p50 stored for it. So the condition reads
  stored numbers, never the history.
- **It reads `Unknown` as `NoCostRates` before any push**, and where no rate
  prices an event that the issue's price needs. It reads `NoEstimate` where the
  estimate has too little history, counts no compactions, or predates its
  halves.
- **An issue prices at the rates of the run that builds it.** An issue in an
  initiative prices at `worker.build`, because dispatch-work builds it. Any
  other issue prices at a person's session, the empty run kind, because
  take-issue runs there. Where no row names that run kind, the price reads the
  row whose `run_kind` is null, across every run kind.
- **A push names each event and run kind it sets, and keeps every row it
  leaves out.** An event is `session_start`, `compaction` or `review_round`.
  Each row carries the window it was measured over, its count of events, and
  its p50 and p90 by kind. The two percentiles name the same kinds.

  ```json
  {"rates": [{"event": "compaction", "run_kind": "worker.build",
              "window_start_ts": "2026-11-30T00:00:00Z", "window_end_ts": "2026-12-30T00:00:00Z",
              "count": 1393, "p50": {"cache_read": 2003670}, "p90": {"cache_read": 7371963}}]}
  ```

- **Two guards keep a held rate, and each warns.** `held_reason` in
  `services/cost_rates.py` applies both.
  - A row whose window ends before the held row's is stale, as a retried older
    push is, and warns `cost_rate_stale`.
  - A row counting under half the held row's events per day of window,
    `THIN_SHARE`, is thin and warns `cost_rate_kept`. So a quiet day's read
    after a warehouse rebuild cannot swing every issue's gate. Once a thin row's
    window ends a whole held window after the held one's end, the held rate is
    that old, and the thin row replaces it.
  - A push that writes nothing and keeps nothing warns `cost_rates_unchanged`.
- **A `replace` push sets exactly the rows it names.** It writes each row past
  both guards, and removes every row in force that it leaves out, saying so as
  `cost_rate_removed`. `slate cost-rates set --replace` sends one, so a person
  corrects a wrong rate, or drops a run kind's rate, with no database write.
- **`slate initiatives scenarios <n>` prices each grouping of the initiative's
  open issues.** The rows are the issues as filed, each pair that a dependency
  joins merged into one, and each issue split in two. Decision issues are left
  out. A merged issue takes the first issue's type, both issues' repos, the
  heavier landing, and the summed length and paths. Every row's total covers
  the whole initiative, so rows compare whole, the cheapest first. A row with
  an unpriced issue has no total and sorts last. The matrix draws each
  grouping's compactions from the history on each read, at `worker.build`
  rates.
- **`cli/internal/cli/testdata/cost-rates/measured-30-days-to-2026-12-30.json`
  holds rates read on 2026-12-30 from the warehouse's gold views, over
  2026-11-30 to 2026-12-30 UTC.**
  - A compaction is a row of `gold.compaction_costs`, automatic or manual,
    holding both its summary call and its recovery to the session's next edit.
    Its amount of each kind is the two summed, so each percentile is exact.
  - A fresh start is a row of `gold.session_start_costs` that is no fork and
    reached an edit.
  - A round is a row of `gold.review_round_tokens` whose reviewers were
    measured.
  - The counts were 4,091 fresh starts, 1,393 compactions and 525 rounds. Their
    p50 cache reads were 1.01M, 2.00M and 11.8M.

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
It never falls below a tenth of the p90, at any spend. Where the estimate
counted in other kinds, slate weighs it again from its kinds.

### The decision table

Each row is a case in `tests/services/test_record_scores.py`. Each score is
finite.

| Benefit | Estimate p50, p90 | Spent | Cost | Band | Cost basis |
| --- | --- | --- | --- | --- | --- |
| 2 | 2, 4 | 0 | 2 | week | `estimate` |
| 1 | 4, 8 | 0 | 4 | month | `estimate` |
| 1 | 13, 20 | 0 | 13 | quarter | `estimate` |
| 1 | 14, 20 | 0 | 14 | longer | `estimate` |
| 0 | 2, 4 | 0 | 2 | no_benefit | `estimate` |
| 1 | none; open issues' median 3, 6 | 1 | 2 | month | `median_of_open` |
| 1 | none; every open record's median 3, 6 | 1 | 2 | month | `median_of_all_open` |
| 3 | none anywhere | 50 | 1 | week | `no_estimate` |
| 1 | 10, 40 | 8 | 4 | month | `estimate` |
| 1 | 10, 40 | 12 | 4 | month | `past_median` |
| 1 | 0, 0 | 5 | 1e-9 | week | `past_median` |
| none, or one in another unit | any | any | none | unscored | none |

The bands are weeks to pay back, `cost ÷ benefit`:

- **`week`**: 1 or fewer
- **`month`**: 52/12 or fewer
- **`quarter`**: 13 or fewer
- **`longer`**: more than 13

`no_benefit` and `unscored` follow them. `GET /vocabulary` serves every band as
`bands`, in this order, and `slate vocabulary` prints them.

The edge cases:

- **No benefit judged, or one judged in a unit other than the one in force**:
  unscored. It has no score and sorts after every scored slot.
- **Benefit 0**: the rate sits at its floor, 2^-10. It sorts below every
  payback faster than 1024 weeks, and ties with a slower one.
- **No estimate, while open records of its kind have one**: the median of their
  p50s and the median of their p90s stand in.
- **No estimate, while only open records of other kinds have one**: the
  medians over every open record's estimate stand in. An idea never sized
  draws only on completed promoted ideas, so it often lands here.
- **No estimate anywhere**: every slot costs 1. So benefit alone orders them,
  on one scale.
- **Spent past its p50**: the cost left is the tenth of its p90 that floors
  every cost, and never below 1e-9. Its basis reads `past_median`. That keeps
  the score of a record past its median finite.

### Each active initiative is one slot, and each blocker takes what waits on it

- **An active initiative is one slot.** Its cost is what its root issues have
  left. A root is an open issue in it whose parent is not an open issue in the
  same initiative. A root's spend covers its whole tree, so no child is counted
  twice.
- **An issue in an active initiative takes the initiative's score, unless its
  own is higher.** With no benefit judged, it is never a slot of its own, so it
  is never listed as unscored. It runs in the initiative's slot in rank order,
  as [issues.md](issues.md) gives. When its own score is higher than the
  initiative's placed score, it leaves the slot and keeps its own score. Any
  score is higher than an unscored initiative's. A pinned issue is a slot of
  its own too. `holding_slot` in `services/issue_readiness.py` decides which
  slot holds an issue, for the queue and the score alike.
- **A blocker takes the highest score among what waits on it, at any depth.**
  What waits on an issue is each issue that depends on it, then its parent.
  That is priority inheritance. `issue_waiters` in
  `services/issue_readiness.py` gives those edges to the queue and the score
  alike.

The effective score is the higher of these. Its `inherited_from` names the
record that the score came from. A closed record, and an issue in a someday
initiative, have no score.

**Every read of an issue, an initiative and an idea says where the score places
it.** Each carries `placed_score`, `effective_score`, `effective_band` and
`score_inherited_from`, and so does each row of the initiative board. Each also
carries the record's own `benefit_per_week`, `benefit_unit`, `cost` and
`cost_basis`, as `GET /records/{number}` serves them. `cost` counts in
`cost_unit`, the unit in force. When the weights move the unit, `benefit_unit`
keeps the unit of each earlier judgment. Its record then reads a null `cost`
until upkeep judges it again. So a list carries each record's own benefit and
cost with no read per record. Where `score_inherited_from` is set, the order
ranks the record by that record's score, and its own benefit and cost can read
null. A queue
row carries `score`, the placed score it sorts at, beside `band` and
`score_inherited_from`. `GET /records/{number}` adds `effective_band` to the
score it already answers.

**The process derives every open record's score once and hands that derivation
to each read until a write commits.** A derivation reads the reach of every
record's work, the focus's usage window and each record's pursuits. Its cost
grows with the records and message rows that slate holds. Every link to one
zone shares a derivation, so `US/Eastern` and `America/New_York` derive once
between them. On 2026-12-28, 87 of 203 derivations in 15 minutes were a second
name's, counted from slate's `scores_derived` log lines. So `score_all` holds
one derivation per zone, until one of these happens:

- **A write commits.** Every write leaves a row in `audit_trail`.
  `services/trail_marks.py` marks the oldest transaction still running, and
  counts the trail rows at or above it. The count grows even when the
  committing transaction drew an earlier id than the last commit's. Its
  `UNRECORDED_WRITES` lists each table that opts out of the trail, with why a
  write to it leaves no held score stale. A session's report ends no
  derivation. `TAKEN_ONCE_HELD_FOR_PASSES` leaves `agent_sessions` out of the
  count, so a report's spend reaches a score within `HELD_FOR`. On 2026-12-26,
  a warehouse backfill sent two to three reports a second. Each ended the held
  derivation, so derivations rose from about 8 a minute to 25–30. The median
  `GET /records/{number}` then rose from 0.3–0.6 s to 7.5 s, measured from
  slate's spans in the warehouse.
- **The day changes in the reader's zone.** The day can change the focus in
  force.
- **`HELD_FOR` passes.** A score drifts with its age and its usage window.

A transaction that has written reads its own rows, so it derives on its own and
holds nothing. Readers that miss board the next derivation for their zone, as
writers share a group commit. So a burst of reads after a write derives once.
When that derivation fails, each reader aboard gets its error. A derivation
opens a connection of its own, so it never waits for one that a waiting reader
holds. The heaviest query sums each record's amounts
per worklog span before it joins the reach of the work. So the join reads one
row per span rather than one per moment.

## Upkeep places a slot again only when its score moves past `replace_threshold`

An upkeep pass's `finish` writes `placed_score` and `placed_ts` on each slot
whose effective score moved more than `replace_threshold` from where it was
placed. It also places each slot that gains or loses a score. The threshold is
in log2 units, so 1.0 places a slot again once its payback rate doubles or
halves. That hysteresis keeps a small change in usage or age from moving the
order on every pass.

- An issue in its initiative's slot is written at the slot's placed score,
  each time that score moves. When the finish takes an issue out of the slot,
  it writes the issue's own score at once, whatever the threshold. When the
  issue returns, the finish writes the slot's score again. So the queue reads
  which slot holds an issue from the two placed scores alone.
- The placement is stamped with the pass. In the summary, `placed` lists
  each slot with `placed_from` and `placed_at`. One `placed` line counts them.
- `undo` leaves placements alone, because the next finish would place the
  slot again.
- A placement or a judgment alone settles no finding, because it says nothing
  about what the finding names.
- `pending` counts each benefit judged outside a pass under `rescorings`, and
  each applied weights row too. Neither sets `waiting`, because no agent has
  anything to read in them.

## Each benefit is judged on its own route, under `slate.records.judge`

`PUT /records/{number}/benefit` takes `benefit_per_week` and `benefit_reason`.
It records the cost unit in force beside them as `benefit_unit`, and `slate
show` prints the benefit in that unit. Its default answer is the judgment
alone. Under the resource media type it answers the record as its kind's
writes do, read after the judgment, so `status` carries the new benefit and
score. The CLI sends it from the edits of an issue, an initiative and an idea:

```bash
slate issues edit 412 --benefit-per-week 2 --benefit-reason "Every sync after it starts clean"
slate initiatives edit 398 --benefit-per-week 40000 --benefit-reason "…"
slate ideas edit 1860 --benefit-per-week 0 --benefit-reason "The schedule already covers it"
```

- **The two flags go together.** The benefit is 0 or more per week. The reason
  cannot be empty. Each new judgment replaces the last.
- **When an edit also changes other fields, the CLI writes them first**, then
  the judgment.
- **Every edit's `--json` prints the record as its resource under `resource`.**
  With the benefit flags, it prints the judgment's answer. The API reads that
  record after the judgment, so its `status` carries the new score. The edit's
  side effects and warnings come before the judgment's.
- **A judgment alone asks a service grant for `slate.records.read` and
  `slate.records.judge`.** It reads the record first to learn its number. That
  read resolves an initiative's name or a record's id. It also refuses a record
  of another kind.
- **`ideas edit` stays a person's verb for an idea's title, description and
  tags.** `slate.records.plan` reaches its pursuits alone, and the handler
  refuses a scoped edit carrying any other field.
- **An idea's size is judged on `PUT /ideas/{id}/size`, under
  `slate.records.judge`.** It takes `issues`, 1 or more, and `reason`, and
  answers the idea as its edit does. The CLI sends it from
  `slate ideas size 1860 --issues 3 --reason "…"`. The idea's `status.size`
  holds the judgment, with `current` false once the description has changed
  since. The write draws the idea's estimate again at its commit.
- **A fold carries the benefit and its unit only where the target has none**,
  and names `benefit_carried` among its side effects.

The scope's grant is its own, per the rule that a service scope covers one
noun's writes. `slate.weights.write` reaches `PUT /weights` alone.
`slate.records.read` reaches `GET /weights` and `GET /weights/history`. It also
reaches each record's score and estimate on `GET /records/{number}`.
