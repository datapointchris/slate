package api

import (
	"context"
	"net/http"
	"net/url"
	"strconv"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// The issue statuses, in lifecycle order. `incoming` holds what a machine filed
// until someone accepts it. Whether anyone works an open issue is its claim.
const (
	IssueStatusIncoming  = "incoming"
	IssueStatusOpen      = "open"
	IssueStatusCompleted = "completed"
	IssueStatusCanceled  = "canceled"
	IssueStatusAll       = "all"
)

// IssueStatuses is what --status lists, in the order help lists them.
var IssueStatuses = []string{
	IssueStatusIncoming, IssueStatusOpen, IssueStatusCompleted, IssueStatusCanceled, IssueStatusAll,
}

// IssueCreateStatuses are where a new issue may start.
var IssueCreateStatuses = []string{IssueStatusIncoming, IssueStatusOpen}

// IssueTypeDecision is the one type that changes what happens to an issue: it
// waits on a person, so the queue lists it at step decide, and holding the
// queue's head leaves it out unless asked for.
const IssueTypeDecision = "decision"

// IssueTypes is what --type accepts and the guided form offers. It matches the
// API's issue_types table, so a type added there is added here too.
var IssueTypes = []string{"bug", "feature", "task", "chore", IssueTypeDecision}

// HoldsOnlyMerge reports whether the edge lets the dependent start.
func HoldsOnlyMerge(s IssueDependencySummary) bool {
	return s.Holds == HoldsMerge
}

// DeclaredMember is one repo a write declares in an issue's footprint, with the
// paths its change makes there, each relative to that repo's root.
type DeclaredMember struct {
	Repo  string   `json:"repo"`
	Paths []string `json:"paths,omitempty"`
}

// Declared is what joined_by reads on a member that a write declared, where a
// member a commit link added reads that commit's sha.
const Declared = "declared"

// Footprint is an issue's footprint as an answer gives it. Where the answer
// names none but names a repo, as an API release before footprints answers,
// it is that repo and its paths as the one declared member.
func Footprint(footprint []FootprintMember, repo *string, paths []string) []FootprintMember {
	if len(footprint) > 0 || repo == nil {
		return footprint
	}
	return []FootprintMember{{Repo: *repo, Paths: paths, JoinedBy: Declared}}
}

// FootprintRepos is each repo of a footprint, in its order.
func FootprintRepos(footprint []FootprintMember) []string {
	repos := make([]string, len(footprint))
	for i, member := range footprint {
		repos[i] = member.Repo
	}
	return repos
}

// IssueCreateInput is the body for POST /issues. Only Title is required. The
// references take a number or a UUID for an issue, and a name or a UUID for an
// initiative; the API resolves either. Refs are linked as the caller. PinFor
// and PinVia go together, and only a service's filing sends them: the person
// whose pin it carries, and the ref that carried it, such as a capture.
type IssueCreateInput struct {
	Title             string           `json:"title"`
	Description       *string          `json:"description,omitempty"`
	Acceptance        *string          `json:"acceptance,omitempty"`
	Repo              *string          `json:"repo,omitempty"`
	Type              *string          `json:"type,omitempty"`
	Status            *string          `json:"status,omitempty"`
	DeferredUntilDate *string          `json:"deferred_until_date,omitempty"`
	Autofix           *bool            `json:"autofix,omitempty"`
	Initiative        *string          `json:"initiative,omitempty"`
	Parent            *string          `json:"parent,omitempty"`
	DiscoveredFrom    *string          `json:"discovered_from,omitempty"`
	Labels            []string         `json:"labels,omitempty"`
	Tags              []string         `json:"tags,omitempty"`
	Pursuits          []int            `json:"pursuits,omitempty"`
	DependsOn         []string         `json:"depends_on,omitempty"`
	Paths             []string         `json:"paths,omitempty"`
	Footprint         []DeclaredMember `json:"footprint,omitempty"`
	Refs              []string         `json:"refs,omitempty"`
	PinFor            *string          `json:"pin_for,omitempty"`
	PinVia            *string          `json:"pin_via,omitempty"`
}

// IssueUpdateInput is a partial update. A field left nil is not sent. A field
// to empty goes in the clear list UpdateIssue takes, which sends it as an
// explicit null. Status changes through here too, and the server stamps
// closed_ts and ends the claim as the new status requires. ClosedBy names who
// is closing it, and only goes with a closed status; left nil, the server
// records the signed-in user.
type IssueUpdateInput struct {
	Title             *string           `json:"title,omitempty"`
	Description       *string           `json:"description,omitempty"`
	Acceptance        *string           `json:"acceptance,omitempty"`
	Repo              *string           `json:"repo,omitempty"`
	Type              *string           `json:"type,omitempty"`
	Status            *string           `json:"status,omitempty"`
	StatusReason      *string           `json:"status_reason,omitempty"`
	DeferredUntilDate *string           `json:"deferred_until_date,omitempty"`
	Autofix           *bool             `json:"autofix,omitempty"`
	Initiative        *string           `json:"initiative,omitempty"`
	Parent            *string           `json:"parent,omitempty"`
	DiscoveredFrom    *string           `json:"discovered_from,omitempty"`
	DuplicateOf       *string           `json:"duplicate_of,omitempty"`
	ClosedBy          *string           `json:"closed_by,omitempty"`
	Labels            *[]string         `json:"labels,omitempty"`
	Paths             *[]string         `json:"paths,omitempty"`
	Footprint         *[]DeclaredMember `json:"footprint,omitempty"`
	Tags              *[]string         `json:"tags,omitempty"`
	Pursuits          *[]int            `json:"pursuits,omitempty"`
}

// IssueFilter narrows a list. A zero field narrows nothing. Repo is a pointer
// because an empty string is its own question: the issues no single repo owns.
// A pointer field's zero value is an answer too, so nil is what narrows nothing.
// Ref is a prefix: the issues carrying a ref that starts with it.
type IssueFilter struct {
	Status      string
	Repo        *string
	Type        string
	Label       string
	Tag         string
	Pursuit     string
	Initiative  string
	Parent      string
	Band        string
	Blocked     *bool
	Autofixable *bool
	ClosedBy    string
	Search      string
	Ref         string
}

func (f IssueFilter) query() url.Values {
	query := repoQuery(f.Repo)
	for name, value := range map[string]string{
		"status":     f.Status,
		"type":       f.Type,
		"label":      f.Label,
		"tag":        f.Tag,
		"pursuit":    f.Pursuit,
		"initiative": f.Initiative,
		"parent":     f.Parent,
		"band":       f.Band,
		"closed_by":  f.ClosedBy,
		"search":     f.Search,
		"ref":        f.Ref,
	} {
		if value != "" {
			query.Set(name, value)
		}
	}
	if f.Blocked != nil {
		query.Set("blocked", strconv.FormatBool(*f.Blocked))
	}
	if f.Autofixable != nil {
		query.Set("autofixable", strconv.FormatBool(*f.Autofixable))
	}
	return query
}

// ReadyFilter narrows the ready issues. HoldNextClaim takes from them at step
// build, which refuses Type decision, and QueueFilter carries it beside its step.
type ReadyFilter struct {
	Repo        *string `json:"repo,omitempty"`
	Type        string  `json:"type,omitempty"`
	Label       string  `json:"label,omitempty"`
	Tag         string  `json:"tag,omitempty"`
	Pursuit     string  `json:"pursuit,omitempty"`
	Initiative  string  `json:"initiative,omitempty"`
	Autofixable *bool   `json:"autofixable,omitempty"`
	// Free keeps the issues in no initiative when true, and those in one when false.
	Free *bool `json:"free,omitempty"`
}

func (f ReadyFilter) query() url.Values {
	query := repoQuery(f.Repo)
	for name, value := range map[string]string{
		"type": f.Type, "label": f.Label, "tag": f.Tag, "pursuit": f.Pursuit, "initiative": f.Initiative,
	} {
		if value != "" {
			query.Set(name, value)
		}
	}
	if f.Autofixable != nil {
		query.Set("autofixable", strconv.FormatBool(*f.Autofixable))
	}
	if f.Free != nil {
		query.Set("free", strconv.FormatBool(*f.Free))
	}
	return query
}

// RankMove places a record directly before or after another record, of any
// kind. Exactly one of the two is set.
type RankMove struct {
	Before string `json:"before,omitempty"`
	After  string `json:"after,omitempty"`
}

// Every read that returns an issue takes a DayZone. Readiness turns on whether
// a deferral day has arrived, and the zone names the calendar that answers it.
// An empty zone leaves the server to read it in the user's preference.

func issuePath(ref string, rest ...string) string {
	path := "/issues/" + url.PathEscape(ref)
	for _, segment := range rest {
		path += "/" + url.PathEscape(segment)
	}
	return path
}

func zoneQuery(zone DayZone) url.Values {
	query := url.Values{}
	setZone(query, zone)
	return query
}

func setZone(query url.Values, zone DayZone) {
	if zone != "" {
		query.Set("timezone", string(zone))
	}
}

// ListIssues returns issues in queue order: unclosed first by placed score
// and rank, then closed ones latest first. An empty Status takes the
// API's default, every issue not yet completed or canceled. The window
// narrows on when an issue closed.
func (c *Client) ListIssues(ctx context.Context, filter IssueFilter, window Window, zone DayZone, limit *int) ([]Issue, error) {
	query := filter.query()
	applyWindow(query, window)
	setZone(query, zone)
	var issues []Issue
	if _, err := c.readPages(ctx, "/issues", query, limit, "items", &issues); err != nil {
		return nil, err
	}
	return issues, nil
}

// GetIssue returns one issue by number or UUID, with its children, comments
// and documents. Its resource answer carries the issue's latest `changes`.
func (c *Client) GetIssue(ctx context.Context, ref string, zone DayZone, changes *int) (IssueDetail, error) {
	var issue IssueDetail
	if err := c.Get(ctx, withQuery(issuePath(ref), changesQuery(zoneQuery(zone), changes)), &issue); err != nil {
		return IssueDetail{}, err
	}
	return issue, nil
}

// CreateIssue files an issue and returns it.
func (c *Client) CreateIssue(ctx context.Context, in IssueCreateInput, zone DayZone) (IssueWritten, error) {
	var written IssueWritten
	if err := c.Send(ctx, http.MethodPost, withQuery("/issues", zoneQuery(zone)), in, &written); err != nil {
		return IssueWritten{}, err
	}
	return written, nil
}

// UpdateIssue applies a partial update. Each field named in clear (API JSON
// keys) is sent as an explicit null, which is the only way to empty it.
func (c *Client) UpdateIssue(ctx context.Context, ref string, in IssueUpdateInput, clear []string, zone DayZone) (IssueWritten, error) {
	body, err := transport.MergeClearNulls(in, clear)
	if err != nil {
		return IssueWritten{}, err
	}
	var written IssueWritten
	if err := c.Send(ctx, http.MethodPatch, withQuery(issuePath(ref), zoneQuery(zone)), body, &written); err != nil {
		return IssueWritten{}, err
	}
	return written, nil
}

// DeleteIssue removes an issue, its edges, claims, worklogs, documents and
// comments. The answer names what it took and each issue that lost its link to
// it, giving each time in zone.
func (c *Client) DeleteIssue(ctx context.Context, ref string, zone DayZone) (RecordDeleted, error) {
	var deleted RecordDeleted
	if err := c.Send(ctx, http.MethodDelete, withQuery(issuePath(ref), zoneQuery(zone)), nil, &deleted); err != nil {
		return RecordDeleted{}, err
	}
	return deleted, nil
}

// RankIssue places an issue directly before or after another record.
func (c *Client) RankIssue(ctx context.Context, ref string, move RankMove, zone DayZone) (IssueWritten, error) {
	var written IssueWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(issuePath(ref, "rank"), zoneQuery(zone)), move, &written); err != nil {
		return IssueWritten{}, err
	}
	return written, nil
}
