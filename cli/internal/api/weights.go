package api

import (
	"context"
	"net/http"
	"net/url"
	"time"
)

// ScoreWeights weighs each factor of a slot's score. ReplaceThreshold is how
// far, in log2 units, a slot's score moves before an upkeep finish places it
// again.
type ScoreWeights struct {
	DelayCostOverCost float64 `json:"delay_cost_over_cost"`
	Focus             float64 `json:"focus"`
	Age               float64 `json:"age"`
	ReplaceThreshold  float64 `json:"replace_threshold"`
}

// Weights is the weights in force, or one row applied before them. Defaults
// is true where no file was applied, and ID, AppliedTS, AppliedBy and Digest
// are then nil. Digest is the sha256 of the applied file's bytes.
type Weights struct {
	ID        *int               `json:"id"`
	Defaults  bool               `json:"defaults"`
	AppliedTS *time.Time         `json:"applied_ts"`
	AppliedBy *string            `json:"applied_by"`
	Digest    *string            `json:"digest"`
	Unit      string             `json:"unit"`
	Basis     string             `json:"basis"`
	Kinds     map[string]float64 `json:"kinds"`
	Score     ScoreWeights       `json:"score"`
}

// WeightsWritten is the answer to applying a weights file.
type WeightsWritten struct {
	Weights Weights `json:"weights"`
	WriteEffects
}

type weightsSetInput struct {
	File string `json:"file"`
}

// GetWeights reads the weights in force, or slate's defaults where none was applied.
func (c *Client) GetWeights(ctx context.Context) (Weights, error) {
	var weights Weights
	err := c.get(ctx, "/weights", &weights)
	return weights, err
}

// ListWeights reads every applied row, the newest first.
func (c *Client) ListWeights(ctx context.Context, limit *int) ([]Weights, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var rows []Weights
	err := c.get(ctx, withQuery("/weights/history", query), &rows)
	return rows, err
}

// SetWeights applies a weights file's text as the row in force. The API hashes
// the text's bytes, so the file is sent as it was read. A warning names a
// moment in zone.
func (c *Client) SetWeights(ctx context.Context, file string, zone DayZone) (WeightsWritten, error) {
	var written WeightsWritten
	err := c.send(ctx, http.MethodPut, withQuery("/weights", zoneQuery(zone)), weightsSetInput{File: file}, &written)
	return written, err
}

// BenefitJudgment is what having a record done is worth per week, in the cost
// unit of the weights in force, and why.
type BenefitJudgment struct {
	BenefitPerWeek float64 `json:"benefit_per_week"`
	Reason         string  `json:"reason"`
}

// BenefitWritten is the answer to judging a record's benefit.
type BenefitWritten struct {
	Number         int     `json:"number"`
	BenefitPerWeek float64 `json:"benefit_per_week"`
	BenefitReason  string  `json:"benefit_reason"`
	WriteEffects
}

// JudgeBenefit sets a record's benefit and its reason, replacing an earlier judgment.
func (c *Client) JudgeBenefit(ctx context.Context, ref string, judgment BenefitJudgment) (BenefitWritten, error) {
	var written BenefitWritten
	err := c.send(ctx, http.MethodPut, "/records/"+url.PathEscape(ref)+"/benefit", judgment, &written)
	return written, err
}
