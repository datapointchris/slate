package api

import (
	"context"
	"net/http"
	"net/url"
	"time"
)

// RuleInForce is the rule that decides which steps run, as the deployment
// states it. Statement is nil where the deployment names none.
type RuleInForce struct {
	Statement *string `json:"statement"`
}

// StepOutcome is how many of a step's review points were accepted, changed
// and rejected. Caught is accepted plus changed.
type StepOutcome struct {
	InitiativeNumber int       `json:"initiative_number"`
	Step             string    `json:"step"`
	Accepted         int       `json:"accepted"`
	Changed          int       `json:"changed"`
	Rejected         int       `json:"rejected"`
	Caught           int       `json:"caught"`
	RecordedTS       time.Time `json:"recorded_ts"`
	RecordedBy       string    `json:"recorded_by"`
}

// StepHistory is the outcomes of one step on the initiatives nearest in size.
type StepHistory struct {
	Outcomes    int     `json:"outcomes"`
	LikeNumbers []int   `json:"like_numbers"`
	Caught      int     `json:"caught"`
	Cost        float64 `json:"cost"`
}

// StepRecommendation is one step's recommendation, nil where history is too
// thin, with the figures behind it and the initiative's own outcome and cost.
type StepRecommendation struct {
	Step                        string       `json:"step"`
	Recommendation              *string      `json:"recommendation"`
	Note                        string       `json:"note"`
	ExpectedCatch               *float64     `json:"expected_catch"`
	ExpectedCost                *float64     `json:"expected_cost"`
	CatchPerCost                *float64     `json:"catch_per_cost"`
	BaselineCatchPerCost        *float64     `json:"baseline_catch_per_cost"`
	ProbabilityRunBeatsBaseline *float64     `json:"probability_run_beats_baseline"`
	History                     StepHistory  `json:"history"`
	Planned                     bool         `json:"planned"`
	Outcome                     *StepOutcome `json:"outcome"`
	Cost                        *float64     `json:"cost"`
}

// InitiativeStepRecommendations is each planning step's recommendation for one
// initiative, beside the rule that decides, as initiative-steps.schema.json
// describes it.
type InitiativeStepRecommendations struct {
	Number      int                  `json:"number"`
	Title       string               `json:"title"`
	Unit        string               `json:"unit"`
	Issues      int                  `json:"issues"`
	Repos       int                  `json:"repos"`
	Bandit      string               `json:"bandit"`
	Rule        RuleInForce          `json:"rule"`
	RuleDecides bool                 `json:"rule_decides"`
	Steps       []StepRecommendation `json:"steps"`
}

// DepthHistory is the completed issues nearest one issue taken at one depth.
type DepthHistory struct {
	Depth       string   `json:"depth"`
	Issues      int      `json:"issues"`
	LikeNumbers []int    `json:"like_numbers"`
	CostP50     *float64 `json:"cost_p50"`
}

// IssueSteps is one issue's planning depth, read from its documents, as
// issue-steps.schema.json describes it.
type IssueSteps struct {
	Number         int            `json:"number"`
	Title          string         `json:"title"`
	Status         string         `json:"status"`
	Depth          string         `json:"depth"`
	Documents      []string       `json:"documents"`
	Recommendation *string        `json:"recommendation"`
	Note           string         `json:"note"`
	Unit           string         `json:"unit"`
	History        []DepthHistory `json:"history"`
	Rule           RuleInForce    `json:"rule"`
	RuleDecides    bool           `json:"rule_decides"`
}

// StepOutcomeInput is what a step's review caught.
type StepOutcomeInput struct {
	Accepted int `json:"accepted"`
	Changed  int `json:"changed"`
	Rejected int `json:"rejected"`
}

// StepOutcomeWritten is the answer to recording a step's outcome.
type StepOutcomeWritten struct {
	Outcome StepOutcome `json:"outcome"`
	WriteEffects
}

// GetInitiativeSteps reads each planning step's recommendation for an
// initiative named by number or name.
func (c *Client) GetInitiativeSteps(ctx context.Context, ref string) (InitiativeStepRecommendations, error) {
	var steps InitiativeStepRecommendations
	err := c.get(ctx, initiativePath(ref)+"/steps", &steps)
	return steps, err
}

// PutStepOutcome records what a step's review caught on an initiative,
// replacing what an earlier write recorded.
func (c *Client) PutStepOutcome(ctx context.Context, ref, step string, in StepOutcomeInput) (StepOutcomeWritten, error) {
	var written StepOutcomeWritten
	path := initiativePath(ref) + "/steps/" + url.PathEscape(step) + "/outcome"
	err := c.send(ctx, http.MethodPut, path, in, &written)
	return written, err
}

// GetIssueSteps reads one issue's planning depth.
func (c *Client) GetIssueSteps(ctx context.Context, ref string) (IssueSteps, error) {
	var steps IssueSteps
	err := c.get(ctx, issuePath(ref, "steps"), &steps)
	return steps, err
}
