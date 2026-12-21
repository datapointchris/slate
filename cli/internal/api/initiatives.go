package api

import (
	"context"
	"net/http"
	"net/url"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// InitiativeStatuses is what an initiative's --status accepts.
var InitiativeStatuses = []string{"active", "someday", "completed", "dropped", "all"}

// InitiativeSorts is what an initiative list's --sort accepts. score is the
// order to work them in, and the API's default.
var InitiativeSorts = []string{"score", "open", "newest"}

// InitiativeStatusesClosed are the statuses whose initiative the API refuses
// to file a new issue into until it is reopened.
var InitiativeStatusesClosed = []string{"completed", InitiativeStatusDropped}

// InitiativeStatusDropped is an initiative given up on, which a tree marks as
// it marks a canceled issue.
const InitiativeStatusDropped = "dropped"

// InitiativeOptionalSteps is what --not-planned accepts: every worklog step but
// those in InitiativeAlwaysPlannedSteps.
var InitiativeOptionalSteps = []string{"shape", "design", "retro"}

// InitiativeAlwaysPlannedSteps is each step every initiative runs, with why
// --not-planned refuses it.
var InitiativeAlwaysPlannedSteps = map[string]string{
	"preflight": "work large enough to be an initiative needs one",
	"build":     "an initiative's issues are its build",
}

// InitiativeReviewedSteps is what step-outcome's --step accepts: every worklog
// step but build, whose issues pull requests judge.
var InitiativeReviewedSteps = []string{"shape", "design", "preflight", "retro"}

// InitiativeCreateInput is the body for POST /initiatives. The initiative stands
// unscored until a benefit is judged. Refs are linked as the caller.
type InitiativeCreateInput struct {
	Name        string   `json:"name"`
	Summary     string   `json:"summary"`
	Description *string  `json:"description,omitempty"`
	Autofix     *bool    `json:"autofix,omitempty"`
	Tags        []string `json:"tags,omitempty"`
	Pursuits    []int    `json:"pursuits,omitempty"`
	// NotPlannedSteps left empty plans every step.
	NotPlannedSteps []string `json:"not_planned_steps,omitempty"`
	Refs            []string `json:"refs,omitempty"`
}

// InitiativeUpdateInput is a partial update, cleared the way IssueUpdateInput
// is. Tags, Pursuits and NotPlannedSteps each replace the whole set, and every
// issue in it reads the new tags and pursuits.
type InitiativeUpdateInput struct {
	Name            *string   `json:"name,omitempty"`
	Summary         *string   `json:"summary,omitempty"`
	Description     *string   `json:"description,omitempty"`
	Status          *string   `json:"status,omitempty"`
	StatusReason    *string   `json:"status_reason,omitempty"`
	Autofix         *bool     `json:"autofix,omitempty"`
	Tags            *[]string `json:"tags,omitempty"`
	Pursuits        *[]int    `json:"pursuits,omitempty"`
	NotPlannedSteps *[]string `json:"not_planned_steps,omitempty"`
}

func initiativePath(ref string) string {
	return "/initiatives/" + url.PathEscape(ref)
}

// InitiativeFilter narrows a list of initiatives. A zero field is left off the
// query, so the API's own default applies. Ref is a prefix: the initiatives
// carrying a ref that starts with it.
type InitiativeFilter struct {
	Status  string
	Sort    string
	Tag     string
	Pursuit string
	Ref     string
}

// ListInitiatives returns initiatives in the order to work them.
func (c *Client) ListInitiatives(ctx context.Context, filter InitiativeFilter, limit *int) ([]Initiative, error) {
	query := url.Values{}
	for name, value := range map[string]string{
		"status": filter.Status, "sort": filter.Sort, "tag": filter.Tag, "pursuit": filter.Pursuit, "ref": filter.Ref,
	} {
		if value != "" {
			query.Set(name, value)
		}
	}
	var initiatives []Initiative
	if _, err := c.readPages(ctx, "/initiatives", query, limit, "items", &initiatives); err != nil {
		return nil, err
	}
	return initiatives, nil
}

// GetInitiative returns one initiative by any reference the API resolves, with
// its claim history. Its resource answer carries the initiative's latest
// `changes`.
func (c *Client) GetInitiative(ctx context.Context, ref string, changes *int) (InitiativeDetail, error) {
	var initiative InitiativeDetail
	if err := c.Get(ctx, withQuery(initiativePath(ref), changesQuery(url.Values{}, changes)), &initiative); err != nil {
		return InitiativeDetail{}, err
	}
	return initiative, nil
}

// CreateInitiative starts an initiative.
func (c *Client) CreateInitiative(ctx context.Context, in InitiativeCreateInput) (InitiativeWritten, error) {
	var written InitiativeWritten
	if err := c.Send(ctx, http.MethodPost, "/initiatives", in, &written); err != nil {
		return InitiativeWritten{}, err
	}
	return written, nil
}

// UpdateInitiative applies a partial update, sending each field in clear as
// null. The answer's messages give each time in zone.
func (c *Client) UpdateInitiative(ctx context.Context, ref string, in InitiativeUpdateInput, clear []string, zone DayZone) (InitiativeWritten, error) {
	body, err := transport.MergeClearNulls(in, clear)
	if err != nil {
		return InitiativeWritten{}, err
	}
	var written InitiativeWritten
	if err := c.Send(ctx, http.MethodPatch, withQuery(initiativePath(ref), zoneQuery(zone)), body, &written); err != nil {
		return InitiativeWritten{}, err
	}
	return written, nil
}

// DeleteInitiative removes an initiative and its claims. Its issues stay,
// belonging to none, and the answer names each of them, giving each time in
// zone.
func (c *Client) DeleteInitiative(ctx context.Context, ref string, zone DayZone) (RecordDeleted, error) {
	var deleted RecordDeleted
	if err := c.Send(ctx, http.MethodDelete, withQuery(initiativePath(ref), zoneQuery(zone)), nil, &deleted); err != nil {
		return RecordDeleted{}, err
	}
	return deleted, nil
}

// ListInitiativesProgress reads the progress of each initiative refs names, by
// any reference the API resolves, in the order named. With none named, the API
// answers every active initiative in the order to work them. The window narrows
// only the closes, and zone is the calendar readiness is read in.
func (c *Client) ListInitiativesProgress(ctx context.Context, refs []string, window Window, zone DayZone) ([]InitiativeProgress, error) {
	query := zoneQuery(zone)
	for _, ref := range refs {
		query.Add("initiative", ref)
	}
	applyWindow(query, window)
	var progress []InitiativeProgress
	if err := c.Get(ctx, withQuery("/initiatives/progress", query), &progress); err != nil {
		return nil, err
	}
	return progress, nil
}
