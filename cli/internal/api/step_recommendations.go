package api

import (
	"context"
	"net/http"
	"net/url"
)

// StepOutcomeInput is what a step's review caught.
type StepOutcomeInput struct {
	Accepted int `json:"accepted"`
	Changed  int `json:"changed"`
	Rejected int `json:"rejected"`
}

// GetInitiativeSteps reads each planning step's recommendation for an
// initiative named by number or name.
func (c *Client) GetInitiativeSteps(ctx context.Context, ref string) (InitiativeStepRecommendations, error) {
	var steps InitiativeStepRecommendations
	err := c.Get(ctx, initiativePath(ref)+"/steps", &steps)
	return steps, err
}

// PutStepOutcome records what a step's review caught on an initiative,
// replacing what an earlier write recorded.
func (c *Client) PutStepOutcome(ctx context.Context, ref, step string, in StepOutcomeInput) (StepOutcomeWritten, error) {
	var written StepOutcomeWritten
	path := initiativePath(ref) + "/steps/" + url.PathEscape(step) + "/outcome"
	err := c.Send(ctx, http.MethodPut, path, in, &written)
	return written, err
}

// GetIssueSteps reads one issue's planning depth.
func (c *Client) GetIssueSteps(ctx context.Context, ref string) (IssueSteps, error) {
	var steps IssueSteps
	err := c.Get(ctx, issuePath(ref, "steps"), &steps)
	return steps, err
}
