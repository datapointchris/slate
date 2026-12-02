package api

import (
	"context"
	"net/http"
	"net/url"
	"time"
)

// TokenKinds are the API keys of the four token kinds a Claude Code transcript
// counts, in the order a reader lists them ahead of any other kind.
var TokenKinds = []string{"uncached_input", "cache_write", "cache_read", "output"}

// Amounts is each kind's amount spent, by the kind's name, such as
// "cache_read" or "hours". The weights in force weigh each into one cost.
type Amounts map[string]float64

// TokenEstimate is the tokens by kind a preflight once expected a piece of work
// to spend, kept as written. A nil kind was not estimated, which differs from an
// estimate of zero.
type TokenEstimate struct {
	UncachedInput *int `json:"uncached_input"`
	CacheWrite    *int `json:"cache_write"`
	CacheRead     *int `json:"cache_read"`
	Output        *int `json:"output"`
}

// ByKind is each kind's estimate, in TokenKinds' order, nil where the kind is not estimated.
func (e TokenEstimate) ByKind() []*int {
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

// SessionSpan is a session's time in one worklog, and what it spent there:
// nil while no moment it reported landed there.
type SessionSpan struct {
	Worklog      string     `json:"worklog"`
	RecordNumber int        `json:"record_number"`
	StartedTS    time.Time  `json:"started_ts"`
	EndedTS      *time.Time `json:"ended_ts"`
	Amounts      Amounts    `json:"amounts"`
}

// AgentSession is a session slate has seen, with what it spent by kind in
// all, in each worklog span, and outside every worklog, as it last reported
// it. Each sum is nil while no moment it covers was reported.
type AgentSession struct {
	ID                     string        `json:"id"`
	Host                   *string       `json:"host"`
	FirstSeenTS            time.Time     `json:"first_seen_ts"`
	UsageReportedTS        *time.Time    `json:"usage_reported_ts"`
	MessageCount           int           `json:"message_count"`
	Amounts                Amounts       `json:"amounts"`
	AmountsOutsideWorklogs Amounts       `json:"amounts_outside_worklogs"`
	Spans                  []SessionSpan `json:"spans"`
}

// SessionWritten is the answer to an amounts report.
type SessionWritten struct {
	Session AgentSession `json:"session"`
	WriteEffects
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
	if err := c.get(ctx, sessionPath(id, ""), &session); err != nil {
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
	if err := c.send(ctx, http.MethodPut, withQuery(sessionPath(id, "amounts"), zoneQuery(zone)), report, &written); err != nil {
		return SessionWritten{}, err
	}
	return written, nil
}
