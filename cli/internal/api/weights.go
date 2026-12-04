package api

import (
	"context"
	"net/http"
	"net/url"
)

type weightsSetInput struct {
	File string `json:"file"`
}

// GetWeights reads the weights in force, or slate's defaults where none was applied.
func (c *Client) GetWeights(ctx context.Context) (WeightsInForce, error) {
	var weights WeightsInForce
	err := c.Get(ctx, "/weights", &weights)
	return weights, err
}

// ListWeights reads every applied row, the newest first.
func (c *Client) ListWeights(ctx context.Context, limit *int) ([]Weights, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var rows []Weights
	err := c.Get(ctx, withQuery("/weights/history", query), &rows)
	return rows, err
}

// SetWeights applies a weights file's text as the row in force. The API hashes
// the text's bytes, so the file is sent as it was read. A warning names a
// moment in zone.
func (c *Client) SetWeights(ctx context.Context, file string, zone DayZone) (WeightsWritten, error) {
	var written WeightsWritten
	err := c.Send(ctx, http.MethodPut, withQuery("/weights", zoneQuery(zone)), weightsSetInput{File: file}, &written)
	return written, err
}

// BenefitJudgment is what having a record done is worth per week, in the cost
// unit of the weights in force, and why.
type BenefitJudgment struct {
	BenefitPerWeek float64 `json:"benefit_per_week"`
	BenefitReason  string  `json:"benefit_reason"`
}

// JudgeBenefit sets a record's benefit and its reason, replacing an earlier judgment.
func (c *Client) JudgeBenefit(ctx context.Context, ref string, judgment BenefitJudgment) (BenefitWritten, error) {
	var written BenefitWritten
	err := c.Send(ctx, http.MethodPut, "/records/"+url.PathEscape(ref)+"/benefit", judgment, &written)
	return written, err
}
