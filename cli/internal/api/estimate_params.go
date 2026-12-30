package api

import (
	"context"
	"net/http"
	"net/url"
)

// GetEstimateParams reads the set of constants every estimate draws its
// reference class with: the newest fitted set, or the code's constants.
func (c *Client) GetEstimateParams(ctx context.Context) (EstimateParams, error) {
	var params EstimateParams
	err := c.Get(ctx, "/estimate-params", &params)
	return params, err
}

// ListEstimateParams reads every fitted set, the newest first.
func (c *Client) ListEstimateParams(ctx context.Context, limit *int) ([]EstimateParams, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var rows []EstimateParams
	err := c.Get(ctx, withQuery("/estimate-params/history", query), &rows)
	return rows, err
}

// FitEstimateParams fits the constants by a walk-forward backtest and puts the
// best set in force. A warning names a moment in zone.
func (c *Client) FitEstimateParams(ctx context.Context, zone DayZone) (EstimateParamsFitted, error) {
	var fitted EstimateParamsFitted
	err := c.Send(ctx, http.MethodPost, withQuery("/estimate-params/fit", zoneQuery(zone)), nil, &fitted)
	return fitted, err
}
