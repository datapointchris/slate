package api

import (
	"context"
	"net/http"
	"net/url"
	"strconv"
)

// FocusShareSet is one pursuit's share in a focus being set.
type FocusShareSet struct {
	Pursuit int     `json:"pursuit"`
	Share   float64 `json:"share"`
}

// FocusSetInput is the body for PUT /focus. UntilDate is the last day the
// focus holds, YYYY-MM-DD.
type FocusSetInput struct {
	Statement string          `json:"statement"`
	UntilDate string          `json:"until_date"`
	Shares    []FocusShareSet `json:"shares"`
}

type focusEndInput struct {
	Reason string `json:"reason"`
}

// PursuitFigures is one pursuit's share, cost, output, usage and factor over
// one window. Share and Factor are nil where no focus is in force or the
// pursuit is not active. SplitCost and SplitOutputTokens may hold a fraction,
// because a worklog reaching two pursuits gives each half of each.
type PursuitFigures struct {
	Number            int      `json:"number"`
	Share             *float64 `json:"share"`
	ShareNamed        bool     `json:"share_named"`
	SplitCost         float64  `json:"split_cost"`
	SplitOutputTokens float64  `json:"split_output_tokens"`
	WorklogCount      int      `json:"worklog_count"`
	Usage             float64  `json:"usage"`
	Factor            *float64 `json:"factor"`
}

// GetFocusStanding reads the focus in force and each pursuit's standing.
func (c *Client) GetFocusStanding(ctx context.Context, zone DayZone) (FocusStanding, error) {
	var standing FocusStanding
	if err := c.Get(ctx, withQuery("/focus", zoneQuery(zone)), &standing); err != nil {
		return FocusStanding{}, err
	}
	if standing.Unit == "" {
		standing.Unit = OutputTokensUnit
		for at := range standing.Pursuits {
			standing.Pursuits[at].SplitCost = standing.Pursuits[at].SplitOutputTokens
		}
		unattributed := &standing.Unattributed
		unattributed.Cost, unattributed.OutsideWorklogsCost = float64(unattributed.OutputTokens), float64(unattributed.OutsideWorklogsOutputTokens)
	}
	return standing, nil
}

// OutputTokensUnit is the unit of an API that predates cost. It sends no unit,
// and its usage is each pursuit's share of output tokens, so its reads take
// their output token figures as their cost.
const OutputTokensUnit = "output tokens"

// GetFocusUsage reads each day of the focus id names, or of the focus in force
// where id is nil.
func (c *Client) GetFocusUsage(ctx context.Context, id *int, zone DayZone) (FocusUsage, error) {
	query := zoneQuery(zone)
	if id != nil {
		query.Set("focus", strconv.Itoa(*id))
	}
	var usage FocusUsage
	if err := c.Get(ctx, withQuery("/focus/usage", query), &usage); err != nil {
		return FocusUsage{}, err
	}
	if usage.Unit == "" {
		usage.Unit = OutputTokensUnit
		for _, day := range usage.Days {
			for at := range day.Pursuits {
				pursuit := &day.Pursuits[at]
				pursuit.SplitCost, pursuit.SplitCostOnDay = pursuit.SplitOutputTokens, pursuit.SplitOutputTokensOnDay
			}
		}
	}
	return usage, nil
}

// ListFocuses returns every focus, the latest set first.
func (c *Client) ListFocuses(ctx context.Context, zone DayZone, limit *int) ([]Focus, error) {
	query := url.Values{}
	setZone(query, zone)
	applyLimit(query, limit)
	var focuses []Focus
	if err := c.Get(ctx, withQuery("/focus/history", query), &focuses); err != nil {
		return nil, err
	}
	return focuses, nil
}

// SetFocus sets a focus from now, ending the one in force.
func (c *Client) SetFocus(ctx context.Context, in FocusSetInput, zone DayZone) (FocusWritten, error) {
	if in.Shares == nil {
		in.Shares = []FocusShareSet{}
	}
	var written FocusWritten
	if err := c.Send(ctx, http.MethodPut, withQuery("/focus", zoneQuery(zone)), in, &written); err != nil {
		return FocusWritten{}, err
	}
	return written, nil
}

// EndFocus ends the focus in force with a reason.
func (c *Client) EndFocus(ctx context.Context, reason string, zone DayZone) (FocusWritten, error) {
	var written FocusWritten
	if err := c.Send(ctx, http.MethodPost, withQuery("/focus/end", zoneQuery(zone)), focusEndInput{reason}, &written); err != nil {
		return FocusWritten{}, err
	}
	return written, nil
}
