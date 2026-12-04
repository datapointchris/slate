package api

import (
	"context"
	"net/http"
	"net/url"
	"time"

	slateclient "github.com/datapointchris/slate/client"
)

// TokenKinds are the API keys of the four token kinds a Claude Code transcript
// counts, in the order a reader lists them ahead of any other kind.
var TokenKinds = []string{"uncached_input", "cache_write", "cache_read", "output"}

// Amounts is each kind's amount spent, by the kind's name, such as
// "cache_read" or "hours". The weights in force weigh each into one cost.
type Amounts = slateclient.AmountsByKind

// EstimateByKind is each kind's estimate, in TokenKinds' order, nil where the kind is not estimated.
func EstimateByKind(e TokenEstimate) []*int {
	return []*int{e.UncachedInput, e.CacheWrite, e.CacheRead, e.Output}
}

// MomentAmounts is one moment a session spent at, with its amount in each
// kind. Key is the reporter's key for the moment, unique across sessions.
type MomentAmounts struct {
	Key      string    `json:"key"`
	SpentTS  time.Time `json:"spent_ts"`
	Model    *string   `json:"model,omitempty"`
	Subagent *string   `json:"subagent,omitempty"`
	Amounts  Amounts   `json:"amounts"`
}

// SessionAmountsReport is every moment a session has spent at so far. It
// replaces whatever the session reported before.
type SessionAmountsReport struct {
	Host    *string         `json:"host,omitempty"`
	Moments []MomentAmounts `json:"moments"`
}

func sessionPath(id, action string) string {
	path := "/sessions/" + url.PathEscape(id)
	if action != "" {
		path += "/" + action
	}
	return path
}

// GetSession reads one agent session with what it spent.
func (c *Client) GetSession(ctx context.Context, id string) (AgentSession, error) {
	var session AgentSession
	if err := c.Get(ctx, sessionPath(id, ""), &session); err != nil {
		return AgentSession{}, err
	}
	return session, nil
}

// ReportSessionAmounts replaces what the session spent with the report's.
// The answer's messages give each time in zone.
func (c *Client) ReportSessionAmounts(ctx context.Context, id string, report SessionAmountsReport, zone DayZone) (SessionWritten, error) {
	if report.Moments == nil {
		report.Moments = []MomentAmounts{}
	}
	var written SessionWritten
	if err := c.Send(ctx, http.MethodPut, withQuery(sessionPath(id, "amounts"), zoneQuery(zone)), report, &written); err != nil {
		return SessionWritten{}, err
	}
	return written, nil
}
