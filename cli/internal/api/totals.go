package api

import (
	"context"
)

// TotalsFilter narrows the worklogs a totals read reaches. Record and Worklog
// are sent when set. A nil Repo narrows nothing, and a pointer to "" reaches
// the issues on no repo.
type TotalsFilter struct {
	Record  string
	Worklog string
	Repo    *string
}

// GetTotals reads the totals of the work the filter reaches inside window.
func (c *Client) GetTotals(ctx context.Context, filter TotalsFilter, window Window) (WorkTotals, error) {
	query := repoQuery(filter.Repo)
	if filter.Record != "" {
		query.Set("record", filter.Record)
	}
	if filter.Worklog != "" {
		query.Set("worklog", filter.Worklog)
	}
	applyWindow(query, window)
	var totals WorkTotals
	if err := c.Get(ctx, withQuery("/totals", query), &totals); err != nil {
		return WorkTotals{}, err
	}
	return totals, nil
}
