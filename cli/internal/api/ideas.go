package api

import (
	"context"
	"net/http"
	"net/url"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// How an idea ended, as Became.How names it.
const (
	IdeaPromoted = "promoted"
	IdeaFolded   = "folded"
)

// IdeaEndings are each way an idea ends.
var IdeaEndings = []string{IdeaFolded, IdeaPromoted}

// A list of ideas reads those still open, those that ended, or both.
const (
	IdeaStateOpen  = "open"
	IdeaStateEnded = "ended"
	IdeaStateAll   = "all"
)

// IdeaStates is what `ideas list --state` accepts.
var IdeaStates = []string{IdeaStateOpen, IdeaStateEnded, IdeaStateAll}

// IdeaCreateInput is the body for POST /ideas. Refs are linked as the caller.
type IdeaCreateInput struct {
	Title       string   `json:"title"`
	Description *string  `json:"description,omitempty"`
	Tags        []string `json:"tags,omitempty"`
	Pursuits    []int    `json:"pursuits,omitempty"`
	Refs        []string `json:"refs,omitempty"`
}

// IdeaUpdateInput is a partial update, cleared the way IssueUpdateInput is.
// Tags and Pursuits each replace the whole set.
type IdeaUpdateInput struct {
	Title       *string   `json:"title,omitempty"`
	Description *string   `json:"description,omitempty"`
	Tags        *[]string `json:"tags,omitempty"`
	Pursuits    *[]int    `json:"pursuits,omitempty"`
}

// The kinds an idea is promoted to, as IdeaPromoteInput.Kind names them.
const (
	PromotedToInitiative = "initiative"
	PromotedToIssue      = "issue"
)

// PromoteKinds are what an idea can be promoted to, the first the default.
var PromoteKinds = []string{PromotedToInitiative, PromotedToIssue}

// PromoteFieldsOfKind are the IdeaPromoteInput fields, by JSON name, that apply
// to one kind alone. The API refuses one sent with the other kind.
var PromoteFieldsOfKind = map[string][]string{
	PromotedToInitiative: {"name", "not_planned_steps", "status", "summary"},
	PromotedToIssue:      {"acceptance", "footprint", "initiative", "parent", "type"},
}

// PromoteSharedFields are the IdeaPromoteInput fields, by JSON name, that apply
// to either kind.
var PromoteSharedFields = []string{"autofix", "description", "pursuits", "tags"}

// IdeaPromoteInput is what an idea becomes under its own number: Kind and the
// fields of that kind. The API refuses a field of the other kind, and an API
// that does not promote in place refuses Kind itself, before it writes. An
// initiative needs Summary, because an idea has none. Each nil field keeps what
// the record holds, and an empty Status takes active.
type IdeaPromoteInput struct {
	Kind        string    `json:"kind"`
	Description *string   `json:"description,omitempty"`
	Tags        *[]string `json:"tags,omitempty"`

	Summary  string  `json:"summary,omitempty"`
	Name     *string `json:"name,omitempty"`
	Status   string  `json:"status,omitempty"`
	Autofix  *bool   `json:"autofix,omitempty"`
	Pursuits *[]int  `json:"pursuits,omitempty"`
	// NotPlannedSteps left empty plans every step, because an idea marks none.
	NotPlannedSteps []string `json:"not_planned_steps,omitempty"`

	Footprint  []DeclaredMember `json:"footprint,omitempty"`
	Type       *string          `json:"type,omitempty"`
	Acceptance *string          `json:"acceptance,omitempty"`
	Initiative *string          `json:"initiative,omitempty"`
	Parent     *string          `json:"parent,omitempty"`
}

func ideaPath(ref string) string {
	return "/ideas/" + url.PathEscape(ref)
}

// IdeaFilter narrows a list of ideas. A zero field narrows nothing, except an
// empty State, which the API reads as open. Ref is a prefix: the ideas
// carrying a ref that starts with it.
type IdeaFilter struct {
	State   string
	Tag     string
	Pursuit string
	Ref     string
}

// ListIdeas returns the ideas in the filter's state, most urgent first.
func (c *Client) ListIdeas(ctx context.Context, filter IdeaFilter, limit *int) ([]Idea, error) {
	query := url.Values{}
	if filter.State != "" {
		query.Set("state", filter.State)
	}
	if filter.Tag != "" {
		query.Set("tag", filter.Tag)
	}
	if filter.Pursuit != "" {
		query.Set("pursuit", filter.Pursuit)
	}
	if filter.Ref != "" {
		query.Set("ref", filter.Ref)
	}
	applyLimit(query, limit)
	var ideas []Idea
	if err := c.Get(ctx, withQuery("/ideas", query), &ideas); err != nil {
		return nil, err
	}
	return ideas, nil
}

// GetIdea returns one idea by number or UUID, with its claim history. Its
// resource answer carries the idea's latest `changes`.
func (c *Client) GetIdea(ctx context.Context, ref string, changes *int) (IdeaDetail, error) {
	var idea IdeaDetail
	if err := c.Get(ctx, withQuery(ideaPath(ref), changesQuery(url.Values{}, changes)), &idea); err != nil {
		return IdeaDetail{}, err
	}
	return idea, nil
}

// CreateIdea records an idea.
func (c *Client) CreateIdea(ctx context.Context, in IdeaCreateInput) (IdeaWritten, error) {
	var written IdeaWritten
	if err := c.Send(ctx, http.MethodPost, "/ideas", in, &written); err != nil {
		return IdeaWritten{}, err
	}
	return written, nil
}

// UpdateIdea applies a partial update, sending each field in clear as null.
func (c *Client) UpdateIdea(ctx context.Context, ref string, in IdeaUpdateInput, clear []string) (IdeaWritten, error) {
	body, err := transport.MergeClearNulls(in, clear)
	if err != nil {
		return IdeaWritten{}, err
	}
	var written IdeaWritten
	if err := c.Send(ctx, http.MethodPatch, ideaPath(ref), body, &written); err != nil {
		return IdeaWritten{}, err
	}
	return written, nil
}

// IdeaSizeJudgment is how many issues an idea's work would take once planned,
// one per session's change, and why.
type IdeaSizeJudgment struct {
	Issues int    `json:"issues"`
	Reason string `json:"reason"`
}

// SizeIdea sets the size an idea's estimate draws from, replacing an earlier
// judgment. It holds as current until the idea's description changes.
func (c *Client) SizeIdea(ctx context.Context, ref string, judgment IdeaSizeJudgment) (IdeaWritten, error) {
	var written IdeaWritten
	if err := c.Send(ctx, http.MethodPut, ideaPath(ref)+"/size", judgment, &written); err != nil {
		return IdeaWritten{}, err
	}
	return written, nil
}

// PromoteIdea turns an idea into an initiative under its own number. A number
// another kind holds is refused. The answer's messages give each time in zone.
func (c *Client) PromoteIdea(ctx context.Context, ref string, in IdeaPromoteInput, zone DayZone) (InitiativeWritten, error) {
	in.Kind = PromotedToInitiative
	var written InitiativeWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(ideaPath(ref)+"/promote", zoneQuery(zone)), in, &written); err != nil {
		return InitiativeWritten{}, err
	}
	return written, nil
}

// PromoteIdeaToIssue turns an idea into an issue under its own number, which
// starts open and drops the idea's pursuits. The answer's messages give each
// time in zone.
func (c *Client) PromoteIdeaToIssue(ctx context.Context, ref string, in IdeaPromoteInput, zone DayZone) (IssueWritten, error) {
	in.Kind = PromotedToIssue
	var written IssueWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(ideaPath(ref)+"/promote", zoneQuery(zone)), in, &written); err != nil {
		return IssueWritten{}, err
	}
	return written, nil
}

// IdeaFoldInput is the body for POST /ideas/{id}/fold. Holder names whose
// claim on the idea moves to the target, or ends where it holds the target too.
type IdeaFoldInput struct {
	Into   string `json:"into"`
	Holder string `json:"holder,omitempty"`
}

// FoldWritten is a fold's answer: the target in its own kind's envelope, so
// exactly one of Idea, Initiative and Issue is set.
type FoldWritten struct {
	Idea       *Idea        `json:"idea,omitempty"`
	Initiative *Initiative  `json:"initiative,omitempty"`
	Issue      *IssueDetail `json:"issue,omitempty"`
	WriteEffects
}

// FoldIdea folds an idea into the idea, initiative or issue that covers its
// work, moving every row there and leading the idea's number there. The
// answer's messages give each time in zone.
func (c *Client) FoldIdea(ctx context.Context, ref string, in IdeaFoldInput, zone DayZone) (FoldWritten, error) {
	var written FoldWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(ideaPath(ref)+"/fold", zoneQuery(zone)), in, &written); err != nil {
		return FoldWritten{}, err
	}
	return written, nil
}

// DeleteIdea removes an idea with its refs, pin and claims. A promoted idea's
// number is not found as an idea, and the refusal names the kind it holds. The
// answer gives each time in zone.
func (c *Client) DeleteIdea(ctx context.Context, ref string, zone DayZone) (RecordDeleted, error) {
	var deleted RecordDeleted
	if err := c.Send(ctx, http.MethodDelete, withQuery(ideaPath(ref), zoneQuery(zone)), nil, &deleted); err != nil {
		return RecordDeleted{}, err
	}
	return deleted, nil
}
