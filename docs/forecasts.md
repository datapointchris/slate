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
- **A week's arrivals** are the cost of each issue filed into the lane that week. A completed one
  counts what it spent. An open one counts its spend and its cost left. A canceled one counts
  nothing.
- **An initiative's own worklogs count in neither rate.** Its shape, design, preflight and retro
  are inside its estimate.
- **Each slot's cost left** is its score's cost. `weights.md` says how the score derives it.
- **Each initiative's cost left** is the larger of its issues' cost left and its estimate left. An
  initiative holds few issues until its design files them, so its issues alone price it low.
- **An initiative with no estimate draws one on each read.** The draw comes from the completed
  initiatives nearest it, as an estimate written at create would. Without it, the score's stand-in
  is a median of open records. Those are mostly issues, so the stand-in prices an initiative as one
  issue. The draw is never stored, and its slot reads `cost_basis: drawn_initiative_estimate`.

## The Monte Carlo replays whole past weeks in random order

A Monte Carlo forecast answers "by when" without fitting a model to the past. It replays the past
many times, in random order, and reads the spread of the results. Drawing each simulated week from
the real weeks, with replacement, is a bootstrap. A week's closes and arrivals are drawn together.
So when a week closed a lot because it filed a lot, the replay keeps both halves of it together.

```python
# src/slate/services/forecasts.py
weeks = whole_weeks_before_this_one(up_to=8)          # Monday starts in the request's `timezone`
weeks = weeks[first_week_with_closes:]                # a lane's history starts when it first closed work
for run in range(1000):
    burned = best = 0
    for ahead in range(104):
        week = random.choice(weeks)                   # seeded, so unchanged records read the same dates
        burned += week.closed - week.arrived
        best = max(best, burned)
        by_week[ahead][run] = best
for slot in lane.slots:                               # in the order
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
- **A date is today plus the weeks.** When half the runs never finish a slot inside 104 weeks, the
  slot has no p50. The CLI prints `beyond` there.

## A lane gets no dates where its history cannot carry them

- **Under four weeks of closes**, the lane prints `too little history: <n> weeks of closes`. Its
  rates are null, because a mean of three weeks is mostly noise.
- **An open record with no cost to price** makes its lane print too little history as well. That
  happens only before any record has completed.
- **Arrivals at or above closes** print `no finish while arrivals outrun closes`, with both rates.
  `no_finish` is true. The burn then drifts flat or down, and the runs that still finish do so by
  luck, so a date from them would be noise.

## `--by` groups the same slots

- **`--by initiative`** lists each initiative with a slot or a close inside the window. Its slots
  finish when the last does.
- It carries `closed_by_week` and `closed_per_week` over every whole week of the window.
- A completed one carries `days_to_complete`. That is the days from the earliest worklog on any of
  its records to its completion.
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
- **A later write for the same step replaces the counts.** A write for `build` is refused.
- **Only a person records an outcome.** No service scope reaches the route.

Each step poses the contextual bandit's question: for this context, which arm pays more? The arms
are run and skip. The context is the initiative's size: its issues, less those canceled, and
the repos they name. Two initiatives are as far apart as the sum of `|log2((a+1)/(b+1))|` over
those two counts.

**Skip catches nothing and costs nothing, so its value is the cost it keeps.** That cost buys catch
elsewhere at the baseline rate: every step's points caught over every step's cost, pooled across
every recorded outcome. A step should run where its own catch per cost beats that rate.

The recommendation is Thompson sampling over the nearest outcomes:

```python
# src/slate/services/step_recommendations.py
like = nearest 20 outcomes of this step on other initiatives, by size distance
k, c = sum(caught), sum(cost)
# Poisson catch per unit of cost; Gamma prior with mean `baseline` and the weight of one point
posterior = Gamma(shape=1 + k, rate=1 / baseline + c)
expected_rate = (1 + k) / (1 / baseline + c)
p_beats = P(posterior > baseline) = poisson_cdf(k, mean=1 + baseline * c)   # exact for a whole k
recommendation = 'run' if p_beats > 0.5 else 'skip'
```

- **Thompson sampling plays each arm with the probability that it is the better one.** The read
  prints that probability as `probability_run_beats_baseline`. A reader then sees how sure history
  is.
- **The posterior's spread does the exploring.** No constant needs tuning. With little history, a
  step reads near one half.
- **The neighbors are found as estimates find theirs**, by the same nearest-records method that
  `weights.md` describes.

*Rejected:* LinUCB. It fits a linear model of catch on the context and adds an exploration bonus
scaled by a constant. Over a handful of outcomes per step, a linear fit on two features is mostly
noise, and no data sets the constant.

*Rejected:* epsilon-greedy. It explores at a fixed rate whatever the evidence says.

## A step with too little history leaves the rule to decide

- **Under five outcomes like it**, a step prints `too little history: <n> <step> outcomes like it,
  so the rule decides`.
- **When no review recorded a step while others have outcomes**, the step prints
  `no catch recorded: the rule decides`.

The deployment names its rule in `SLATE_STEP_RULE`. Every steps read carries it as
`rule.statement`, beside `rule_decides: true`. The rule decides even where history speaks.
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

`cli/internal/cli/forecast.schema.json`, `initiative-steps.schema.json` and
`issue-steps.schema.json` are each read's JSON Schema, generated from the API's models.
