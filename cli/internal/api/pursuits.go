package api

import (
	"context"
	"net/http"
	"net/url"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// PursuitStatuses is what a pursuit's --status accepts.
var PursuitStatuses = []string{"active", "someday", "completed", "dropped", "all"}

// InPursuits is the pursuits a record read carries, in number order.
type InPursuits struct {
	Pursuits []PursuitSummary `json:"pursuits"`
}

// PursuitCreateInput is the body for POST /pursuits.
type PursuitCreateInput struct {
	Name         string  `json:"name"`
	Summary      string  `json:"summary"`
	Description  *string `json:"description,omitempty"`
	Measure      *string `json:"measure,omitempty"`
	Status       *string `json:"status,omitempty"`
	StatusReason *string `json:"status_reason,omitempty"`
}

// PursuitUpdateInput is a partial update, cleared the way IssueUpdateInput
// is. Every record in the pursuit stays in it.
type PursuitUpdateInput struct {
	Name         *string `json:"name,omitempty"`
	Summary      *string `json:"summary,omitempty"`
	Description  *string `json:"description,omitempty"`
	Measure      *string `json:"measure,omitempty"`
	Status       *string `json:"status,omitempty"`
	StatusReason *string `json:"status_reason,omitempty"`
}

func pursuitPath(ref string) string {
	return "/pursuits/" + url.PathEscape(ref)
}

// ListPursuits returns the pursuits at a status, active first. An empty
// status leaves the API's default, the active ones.
func (c *Client) ListPursuits(ctx context.Context, status string, limit *int) ([]Pursuit, error) {
	query := url.Values{}
	if status != "" {
		query.Set("status", status)
	}
	applyLimit(query, limit)
	var pursuits []Pursuit
	if err := c.Get(ctx, withQuery("/pursuits", query), &pursuits); err != nil {
		return nil, err
	}
	return pursuits, nil
}

// GetPursuit returns one pursuit by its number or its exact name. Its resource
// answer carries the pursuit's latest `changes`.
func (c *Client) GetPursuit(ctx context.Context, ref string, changes *int) (PursuitDetail, error) {
	var pursuit PursuitDetail
	if err := c.Get(ctx, withQuery(pursuitPath(ref), changesQuery(url.Values{}, changes)), &pursuit); err != nil {
		return PursuitDetail{}, err
	}
	return pursuit, nil
}

// CreatePursuit adds a pursuit.
func (c *Client) CreatePursuit(ctx context.Context, in PursuitCreateInput) (PursuitWritten, error) {
	var written PursuitWritten
	if err := c.Send(ctx, http.MethodPost, "/pursuits", in, &written); err != nil {
		return PursuitWritten{}, err
	}
	return written, nil
}

// UpdatePursuit applies a partial update, sending each field in clear as null.
func (c *Client) UpdatePursuit(ctx context.Context, ref string, in PursuitUpdateInput, clear []string) (PursuitWritten, error) {
	body, err := transport.MergeClearNulls(in, clear)
	if err != nil {
		return PursuitWritten{}, err
	}
	var written PursuitWritten
	if err := c.Send(ctx, http.MethodPatch, pursuitPath(ref), body, &written); err != nil {
		return PursuitWritten{}, err
	}
	return written, nil
}
