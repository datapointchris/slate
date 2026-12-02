package api

import (
	"context"
	"time"
)

// TotalsScope is what a read of the work's totals covered, as it named it.
// Each field left nil narrows nothing.
type TotalsScope struct {
	Record  *RecordSummary `json:"record"`
	Worklog *string        `json:"worklog"`
	Repo    *string        `json:"repo"`
	Since   *time.Time     `json:"since"`
	Until   *time.Time     `json:"until"`
}

// ModelTokens is one model's messages and what they spent by kind, so a
// reader can price each kind at that model's rate.
type ModelTokens struct {
	Model        *string `json:"model"`
	MessageCount int     `json:"message_count"`
	Amounts      Amounts `json:"amounts"`
}

// StepTotals is the worklogs at one step that a scope reaches, with their
// sessions, messages and amounts by kind. Step is nil for the worklogs that
// name no step. A session that worked in two steps counts in both. Amounts is
// nil while no moment that these worklogs held was reported.
type StepTotals struct {
	Step         *string `json:"step"`
	WorklogCount int     `json:"worklog_count"`
	SessionCount int     `json:"session_count"`
	MessageCount int     `json:"message_count"`
	Amounts      Amounts `json:"amounts"`
}

// WorkTotals is the worklogs, sessions, links, messages and amounts by kind
// over one scope, each derived by the API on every read. LinkCounts holds
// every link kind, zero where the scope linked none. Amounts is nil while no
// moment it covers was reported. AmountsOutsideWorklogs is the part of
// Amounts that no worklog held, which only a scope naming no record, worklog
// or repo reaches, so it is nil on every other scope. ByStep splits the
// moments that a worklog held by that worklog's step, so its amounts and
// AmountsOutsideWorklogs sum to Amounts.
type WorkTotals struct {
	Scope                  TotalsScope    `json:"scope"`
	WorklogCount           int            `json:"worklog_count"`
	SessionCount           int            `json:"session_count"`
	LinkCounts             map[string]int `json:"link_counts"`
	MessageCount           int            `json:"message_count"`
	Amounts                Amounts        `json:"amounts"`
	AmountsOutsideWorklogs Amounts        `json:"amounts_outside_worklogs"`
	TokensByModel          []ModelTokens  `json:"tokens_by_model"`
	ByStep                 []StepTotals   `json:"by_step"`
}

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
	if err := c.get(ctx, withQuery("/totals", query), &totals); err != nil {
		return WorkTotals{}, err
	}
	return totals, nil
}
