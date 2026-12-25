package api

import (
	"context"
	"net/http"
	"net/url"
	"time"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// The states a worklog reads as, the same three a claim does, derived by the
// API on every read. A live one is under way, an expired one's claim ran out
// and no write has ended it yet, and an ended one is history.
const (
	WorklogStateLive    = "live"
	WorklogStateExpired = "expired"
	WorklogStateEnded   = "ended"
	WorklogStateAll     = "all"
)

// WorklogStates is what `worklogs list --state` accepts.
var WorklogStates = []string{WorklogStateLive, WorklogStateExpired, WorklogStateEnded, WorklogStateAll}

// WorklogSteps are the steps of a record's life a worklog performs, in the
// order a record goes through them.
var WorklogSteps = []string{"shape", "design", "preflight", "build", "retro"}

// The kinds of thing a worklog links, in the order a change reaches main.
const (
	WorklogLinkCommit      = "commit"
	WorklogLinkPullRequest = "pull_request"
	WorklogLinkLanding     = "landing"
)

// WorklogLinkKinds is every kind `worklogs link` sends.
var WorklogLinkKinds = []string{WorklogLinkCommit, WorklogLinkPullRequest, WorklogLinkLanding}

// AgentPlace is the agent session a worklog write moves, and where it runs.
// A nil Session moves no session.
type AgentPlace struct {
	Session   *string `json:"session,omitempty"`
	Host      *string `json:"host,omitempty"`
	Directory *string `json:"directory,omitempty"`
}

// WorklogStartInput opens a worklog with no claim.
type WorklogStartInput struct {
	Record   string  `json:"record"`
	OpenedBy string  `json:"opened_by"`
	Step     *string `json:"step,omitempty"`
	AgentPlace
}

// WorklogLinkInput records one thing a worklog produced. Paths are a commit's
// changed files in Repo, which grow its issue's footprint.
type WorklogLinkInput struct {
	Kind     string   `json:"kind"`
	Ref      string   `json:"ref"`
	Repo     *string  `json:"repo,omitempty"`
	Paths    []string `json:"paths,omitempty"`
	Session  *string  `json:"session,omitempty"`
	LinkedBy string   `json:"linked_by"`
}

// WorklogFilter narrows a list of worklogs. A zero field narrows nothing, and
// an empty State reads the API's default, the live ones.
type WorklogFilter struct {
	Record  string
	Session string
	State   string
	// ChangedSince keeps the worklogs that read differently than they did then. Zero keeps all.
	ChangedSince time.Time
}

func worklogPath(name, action string) string {
	path := "/worklogs/" + url.PathEscape(name)
	if action != "" {
		path += "/" + action
	}
	return path
}

// ListWorklogs returns worklogs, latest started first.
func (c *Client) ListWorklogs(ctx context.Context, filter WorklogFilter, limit *int) ([]Worklog, error) {
	listed, err := c.ListWorklogsSayingWhetherMoreRemain(ctx, filter, limit)
	return listed.Worklogs, err
}

// WorklogList is one read of the worklog list, and whether rows remain past it.
type WorklogList struct {
	Worklogs []Worklog
	Listed
}

// ListWorklogsSayingWhetherMoreRemain is ListWorklogs, with whether the API holds more past limit.
func (c *Client) ListWorklogsSayingWhetherMoreRemain(ctx context.Context, filter WorklogFilter, limit *int) (WorklogList, error) {
	query := url.Values{}
	for name, value := range map[string]string{"record": filter.Record, "session": filter.Session, "state": filter.State} {
		if value != "" {
			query.Set(name, value)
		}
	}
	applyChangedSince(query, filter.ChangedSince)
	ctx, answered := transport.KeepAnsweredHeader(ctx)
	var list WorklogList
	listed, err := c.readPages(ctx, "/worklogs", query, limit, "items", &list.Worklogs)
	if err != nil {
		return WorklogList{}, err
	}
	if err := changedSinceHonored(filter.ChangedSince, answered); err != nil {
		return WorklogList{}, err
	}
	list.Listed = listed
	return list, nil
}

// GetWorklog reads one worklog by its name.
func (c *Client) GetWorklog(ctx context.Context, name string) (Worklog, error) {
	var worklog Worklog
	if err := c.Get(ctx, worklogPath(name, ""), &worklog); err != nil {
		return Worklog{}, err
	}
	return worklog, nil
}

// CurrentWorklog is the live worklog the agent session is in now, or nil when
// it is in none.
func (c *Client) CurrentWorklog(ctx context.Context, session string) (*Worklog, error) {
	var worklog *Worklog
	if err := c.Get(ctx, withQuery("/worklogs/current", url.Values{"session": {session}}), &worklog); err != nil {
		return nil, err
	}
	return worklog, nil
}

// StartWorklog opens a worklog on a record with no claim. The answer's
// messages give each time in zone.
func (c *Client) StartWorklog(ctx context.Context, in WorklogStartInput, zone DayZone) (WorklogWritten, error) {
	var written WorklogWritten
	if err := c.Send(ctx, http.MethodPost, withQuery("/worklogs", zoneQuery(zone)), in, &written); err != nil {
		return WorklogWritten{}, err
	}
	return written, nil
}

// JoinWorklog puts the agent session in the worklog, ending its span in any
// other.
func (c *Client) JoinWorklog(ctx context.Context, name string, place AgentPlace, zone DayZone) (WorklogWritten, error) {
	var written WorklogWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(worklogPath(name, "join"), zoneQuery(zone)), place, &written); err != nil {
		return WorklogWritten{}, err
	}
	return written, nil
}

// FinishWorklog ends the worklog by hand.
func (c *Client) FinishWorklog(ctx context.Context, name, finishedBy string, zone DayZone) (WorklogWritten, error) {
	body := struct {
		FinishedBy string `json:"finished_by"`
	}{finishedBy}
	var written WorklogWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(worklogPath(name, "finish"), zoneQuery(zone)), body, &written); err != nil {
		return WorklogWritten{}, err
	}
	return written, nil
}

// LinkWorklog records a commit, pull request or landing on the worklog.
func (c *Client) LinkWorklog(ctx context.Context, name string, in WorklogLinkInput, zone DayZone) (WorklogWritten, error) {
	var written WorklogWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(worklogPath(name, "links"), zoneQuery(zone)), in, &written); err != nil {
		return WorklogWritten{}, err
	}
	return written, nil
}

// WorklogEdit names what a worklog edit changes, and nothing it leaves nil is
// sent. A Step of "" clears the step.
type WorklogEdit struct {
	Step *string
}

// EditWorklog sets the step of its record's life the worklog performed.
func (c *Client) EditWorklog(ctx context.Context, name string, edit WorklogEdit) (WorklogWritten, error) {
	body := map[string]any{}
	if edit.Step != nil {
		body["step"] = edit.Step
		if *edit.Step == "" {
			body["step"] = nil
		}
	}
	var written WorklogWritten
	if err := c.Send(ctx, http.MethodPatch, worklogPath(name, ""), body, &written); err != nil {
		return WorklogWritten{}, err
	}
	return written, nil
}
