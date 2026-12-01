# Forecasts and step recommendations

`slate forecast` dates when each lane's open work finishes. `slate initiatives steps` and
`slate issues steps` say whether history would run each planning step. All three are reads. None
stores anything, and none changes the order or a plan.

## A lane is the work one kind of taker draws from the order

- **The initiative lane** holds each active initiative, one slot each. A someday initiative is in
  no lane.
- **The free lane** holds each open root issue in no initiative. Its open children's cost sits
  inside it.
- Each lane's slots come in the order `slate next` gives them.

## Throughput is the cost closed each week, not the items closed

Items in slate differ in size by orders of magnitude. So counting closed items says little about
when the next one finishes. Every figure is the weighted cost in the unit that the weights in force
name, as `weights.md` sets out.

- **A week's closes** are the recorded cost of each lane issue completed that week, from its own
  worklogs.
- **A week's arrivals** are the cost of the work new to the lane that week. When a slot's cost
  already holds some work, that work arrives as nothing. Otherwise the burn would subtract it twice.
  - In the free lane, each root issue arrives in the week it was filed. A completed one counts what
    its tree spent. An open one counts that and its cost left. A canceled one counts nothing. A
    root's cost already covers its children.
  - In the initiative lane, each initiative arrives in the week it was created, unless it is
    someday. It counts the cost it closed and its slot's cost left. An initiative's slot already
    covers each issue it files.
- **An initiative's own worklogs close in the week each ends.** Its shape, design, preflight and
  retro are inside its estimate, as they are inside its cost left. Leaving them out of the closes
  would understate the lane's burn by their share of an initiative's cost.
- **An issue's cost left** is its score's cost. `weights.md` says how the score derives it.
- **An initiative's cost left** is the larger of its issues' cost left and its estimate left. An
  initiative holds few issues until its design files them, so its issues alone price it low. The
  score prices it by its issues alone on purpose. That orders the initiatives well, while the
  forecast needs the whole cost.
- **An initiative with no estimate draws one on each read**, where at least `TOO_LITTLE_HISTORY`
  completed initiatives are like it. The draw is the estimate that `write_estimates` would write,
  never stored. Its slot reads `cost_basis: drawn_initiative_estimate`. Without a draw, the score's
  stand-in is a median of open records. Those are mostly issues, so it prices an initiative as one
  issue.

## The Monte Carlo replays whole past weeks in random order

A Monte Carlo forecast answers "by when" without fitting a model to the past. It replays the past
many times, in random order, and reads the spread of the results. Drawing each simulated week from
the real weeks, with replacement, is a bootstrap. A week's closes and arrivals are drawn together.
So when a week closed a lot because it filed a lot, the replay keeps both halves of it together.

```python
# src/slate/services/forecasts.py
weeks = whole_weeks_before_this_one(up_to=WEEKS_OF_HISTORY)   # Monday starts in the request's `timezone`
weeks = weeks[first_week_with_closes:]                # a lane's history starts when it first closed work
for run in range(RUNS):
    burned = best = 0
    for ahead in range(HORIZON_WEEKS):
        week = random.choice(weeks)                   # seeded, so unchanged records read the same dates
        burned += week.closed - week.arrived
        best = max(best, burned)
        by_week[ahead][run] = best
for slot in lane.slots:                               # in the order
    if slot or one ahead of it has no cost to price: undated = 'unpriced_ahead'; continue
    cost = slot.cost_ahead + slot.cost_left
    p50 = first week where half the runs' best >= cost
    p85 = first week where 85 in 100 runs' best >= cost
```

- **One pass answers every slot.** Each run's best burn never falls. So by week t, a run has
  finished a slot exactly when its best burn reaches the slot's cost. Each week's best burns are
  sorted across the runs once. A binary search then reads any slot's p50 and p85, so 500 slots cost
  about what one does.
- **Every arrival lands ahead of every slot.** slate keeps no history of where new work was placed
  when it arrived, so the forecast takes the late case. A slot near the head finishes sooner than
  its dates say whenever new work lands behind it.
- **A date is today plus the weeks.** The horizon is `HORIZON_WEEKS`, carried in the read as
  `horizon_weeks`.

## A missing date carries the reason it is missing

Each slot and each group carries `undated`, null where both its dates are set. The CLI prints the
reason in the date's cell.

| `undated` | When | The CLI prints |
| --- | --- | --- |
| `too_little_history` | The lane has under `TOO_FEW_WEEKS` weeks of closes. Its rates are null, because a mean of a few weeks is mostly noise. | `too little history` |
| `no_finish` | The lane's arrivals are at or above its closes. The burn drifts flat or down, and the runs that still finish do so by luck. | `no finish` |
| `unpriced_ahead` | The slot, or one ahead of it, has no cost to price. That happens only before any record has completed. | `unpriced ahead` |
| `beyond_horizon` | Under 85 in 100 runs finish the slot inside the horizon. Its p50 may still have a date. | `beyond` |

- **The first two hold a whole lane.** The lane's `note` names the reason with its counts, such as
  `no finish while arrivals outrun closes: 30 arriving a week, 20 closed`.
- **An unpriced slot leaves the slots ahead of it dated.** Only it and each slot behind it need its
  cost. The lane's note names the slot.
- **A group takes its slots' reason.** `beyond_horizon` names it only where no slot has another.

## `--by` groups the same slots

- **`--by initiative`** lists each initiative with a slot or a close inside the window. Its slots
  finish when the last does.
- It carries `closed_by_week` and `closed_per_week` over every whole week of the window.
- A completed one carries `days_to_complete`. That is the days from the earliest worklog on any of
  its records, started by its completion, to its completion. One with no such worklog reads null.
- **`--by pursuit`** lists each pursuit that a slot reaches. When a slot reaches two pursuits, it
  sits in both.
- Slots in no initiative, or reaching no pursuit, group under a `null` number.

## A planning step runs where its review catches more than its cost buys elsewhere

An initiative's planning steps are shape, design, preflight and retro. Each ends in a review whose
points are accepted, changed or rejected. `build` always runs, because the initiative's issues are
its build.

```bash
slate initiatives step-outcome 24 --step design --accepted 31 --changed 11 --rejected 6
```

- **A step's catch is its points accepted plus changed.** A rejected point caught nothing.
- **A step's cost is what the initiative's worklogs at that step spent**, in the weights' unit.
- **A later write for the same step replaces the counts.** Two first writes at once leave the later
  one's counts, because the write is one upsert.
- **A write for `build` is refused with 422.** The route takes only the reviewed steps,
  `REVIEWED_STEPS` in `models/worklog.py`. The table's check reads the same set.
- **Only a person records an outcome.** No service scope reaches the route.
- **A fold carries the outcomes to the target initiative.** Where both hold the step, the counts
  add, as the step's worklogs move with it. An undo leaves them on the target, as it leaves
  the worklogs.

Each step poses the contextual bandit's question: for this context, which arm pays more? The arms
are run and skip. The context is the initiative's size: its issues, less those canceled, and
the repos they name. Two initiatives are as far apart as the sum of `|log2((a+1)/(b+1))|` over
those two counts.

**Skip catches nothing and costs nothing, so its value is the cost it keeps.** That cost buys catch
elsewhere at the baseline rate: every step's points caught over every step's cost, pooled across
every recorded outcome. A step should run where its own catch per cost beats that rate.

The recommendation names the arm that Thompson sampling over the nearest outcomes plays more often:

```python
# src/slate/services/step_recommendations.py
like = nearest NEAREST outcomes of this step on other initiatives, by size_distance
k, c = sum(caught), sum(cost)
# Poisson catch per unit of cost; Gamma prior with mean `baseline` and the weight of one point
posterior = Gamma(shape=1 + k, rate=1 / baseline + c)
expected_rate = (1 + k) / (1 / baseline + c)
p_beats = P(posterior > baseline) = poisson_cdf(k, mean=1 + baseline * c)   # exact for a whole k
recommendation = 'run' if p_beats > 0.5 else 'skip'
```

- **Thompson sampling would play run with `p_beats`.** The read draws nothing. It names the arm
  that sampling plays more often, as `bandit: majority_thompson_arm_over_nearest_outcomes`. It
  prints `p_beats` as `probability_run_beats_baseline`. A reader then sees how sure history is.
- **The read needs no exploration of its own.** The rule runs the steps whatever history says, so
  outcomes keep arriving for every step it runs.
- **The prior alone reads e^-1, about 0.37.** A step that catches at exactly the baseline reads just
  under one half, so history skips a tie.
- **An initiative's neighbors are the outcomes nearest it by `size_distance`.** An issue's are its
  estimate's reference class, as `weights.md` describes.

*Rejected:* LinUCB. It fits a linear model of catch on the context and adds an exploration bonus
scaled by a constant. Over a handful of outcomes per step, a linear fit on two features is mostly
noise, and no data sets the constant.

*Rejected:* epsilon-greedy. It explores at a fixed rate whatever the evidence says.

## A step with too little history leaves the rule to decide

- **Under `TOO_LITTLE_HISTORY` outcomes like it**, a step prints `too little history: <n> <step>
  outcomes like it, so the rule decides`.
- **When no review recorded a step while others have outcomes**, the step prints
  `no catch recorded: the rule decides`.

The deployment names its rule in `SLATE_STEP_RULE`. Every steps read carries it as
`rule.statement`, beside `rule_decides: true`. Where the setting is unset, `rule.statement` is null
and the CLI says that no rule is named. The rule decides even where history speaks.
Nothing reads a recommendation to plan or skip a step. It is evidence for whoever revisits the
rule.

## An issue's depth is read from the documents it holds

- **A design document makes it `design`.** A plan document makes it `plan`. Neither makes it
  `one_shot`. A closed issue reads the same way.
- **Its history is the completed issues nearest it**, grouped by depth, each group with its median
  cost.
- **No catch is recorded for an issue**, so the read recommends nothing and the rule decides.

## Routes and scopes

| Route | Scope |
| --- | --- |
| `GET /forecasts?lane=&by=&timezone=` | `slate.records.read` |
| `GET /initiatives/{id}/steps` | `slate.records.read` |
| `GET /issues/{id}/steps` | `slate.records.read` |
| `PUT /initiatives/{id}/steps/{step}/outcome` | none: a person only |

An initiative's name may hold a slash, so `GET /initiatives/release/steps` would reach the steps
read for `release`. Create and rename therefore refuse a name that ends in `/steps` or `/pin`.
`ROUTED_SUFFIXES` holds those suffixes, each of which routes to another read or write.

`cli/internal/cli/forecast.schema.json`, `initiative-steps.schema.json` and
`issue-steps.schema.json` are each read's JSON Schema, generated from the API's models.
