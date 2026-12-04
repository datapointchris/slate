package api

import (
	"context"
	"net/http"
	"net/url"
)

// CheckAddInput is the body for POST /records/{number}/checks.
type CheckAddInput struct {
	Verdict  string      `json:"verdict"`
	Evidence string      `json:"evidence"`
	Cites    []CheckCite `json:"cites"`
	Run      *string     `json:"run,omitempty"`
	Session  *string     `json:"session,omitempty"`
	Host     *string     `json:"host,omitempty"`
}

func recordChecksPath(ref string) string {
	return "/records/" + url.PathEscape(ref) + "/checks"
}

func checkRequestPath(ref string) string {
	return "/records/" + url.PathEscape(ref) + "/check-request"
}

// ListRecordChecks returns an issue's or an initiative's checks, latest first,
// so a limit keeps the latest.
func (c *Client) ListRecordChecks(ctx context.Context, ref string, limit *int) ([]RecordCheck, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var checks []RecordCheck
	if err := c.Get(ctx, withQuery(recordChecksPath(ref), query), &checks); err != nil {
		return nil, err
	}
	return checks, nil
}

// AddRecordCheck records what reading an issue or an initiative found.
func (c *Client) AddRecordCheck(ctx context.Context, ref string, in CheckAddInput) (RecordCheckWritten, error) {
	var written RecordCheckWritten
	if err := c.Send(ctx, http.MethodPost, recordChecksPath(ref), in, &written); err != nil {
		return RecordCheckWritten{}, err
	}
	return written, nil
}

// DueChecks returns each open issue and initiative due a check, first due first.
func (c *Client) DueChecks(ctx context.Context, limit *int) ([]DueCheck, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var due []DueCheck
	if err := c.Get(ctx, withQuery("/checks/due", query), &due); err != nil {
		return nil, err
	}
	return due, nil
}

// RequestCheck marks an issue or an initiative to be checked next.
func (c *Client) RequestCheck(ctx context.Context, ref, reason string) (CheckRequestWritten, error) {
	var written CheckRequestWritten
	body := struct {
		Reason string `json:"reason"`
	}{Reason: reason}
	if err := c.Send(ctx, http.MethodPut, checkRequestPath(ref), body, &written); err != nil {
		return CheckRequestWritten{}, err
	}
	return written, nil
}

// WithdrawCheckRequest clears the mark, leaving the record due at its interval.
func (c *Client) WithdrawCheckRequest(ctx context.Context, ref string) (CheckRequestWritten, error) {
	var written CheckRequestWritten
	if err := c.Send(ctx, http.MethodDelete, checkRequestPath(ref), nil, &written); err != nil {
		return CheckRequestWritten{}, err
	}
	return written, nil
}
