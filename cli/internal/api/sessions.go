package api

import (
	"context"
	"net/http"
	"net/url"
	"time"
)

// Tokens is a count of tokens by kind, never summed across kinds.
type Tokens struct {
	UncachedInput int `json:"uncached_input"`
	CacheWrite    int `json:"cache_write"`
	CacheRead     int `json:"cache_read"`
	Output        int `json:"output"`
}

// TokenKinds are the API keys of the kinds Tokens counts, in its order.
var TokenKinds = []string{"uncached_input", "cache_write", "cache_read", "output"}

// ByKind is each kind's count, in TokenKinds' order.
func (t Tokens) ByKind() []int {
	return []int{t.UncachedInput, t.CacheWrite, t.CacheRead, t.Output}
}

// Plus is t and more summed kind by kind.
func (t Tokens) Plus(more Tokens) Tokens {
	return Tokens{
		UncachedInput: t.UncachedInput + more.UncachedInput, CacheWrite: t.CacheWrite + more.CacheWrite,
		CacheRead: t.CacheRead + more.CacheRead, Output: t.Output + more.Output,
	}
}

// Amounts is each kind's amount spent, by the kind's name, such as
// "cache_read" or "hours". The weights in force weigh each into one cost.
type Amounts map[string]float64

// TokenEstimate is the tokens by kind a piece of work is expected to spend. A
// nil kind was not estimated, which differs from an estimate of zero.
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

// MessageTokens is one model message a session spent tokens on. Key is the
// provider's message id, or where the message was read when it carries none,
// and is unique across sessions.
type MessageTokens struct {
	Key       string    `json:"key"`
	WrittenTS time.Time `json:"written_ts"`
	Model     *string   `json:"model,omitempty"`
	Subagent  *string   `json:"subagent,omitempty"`
	Tokens    Tokens    `json:"tokens"`
}

// SessionUsageReport is every message a session has spent tokens on so far.
// It replaces whatever the session reported before. An API released before
// amounts takes it.
type SessionUsageReport struct {
	Host     *string         `json:"host,omitempty"`
	Messages []MessageTokens `json:"messages"`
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

// SessionSpan is a session's time in one worklog, and the tokens it spent
// there: nil while no message it reported landed there.
type SessionSpan struct {
	Worklog      string     `json:"worklog"`
	RecordNumber int        `json:"record_number"`
	StartedTS    time.Time  `json:"started_ts"`
	EndedTS      *time.Time `json:"ended_ts"`
	Tokens       *Tokens    `json:"tokens"`
	Amounts      Amounts    `json:"amounts"`
}

// AgentSession is a session slate has seen, with what it spent by kind in
// all, in each worklog span, and outside every worklog, as it last reported
// it. Each sum is nil while no moment it covers was reported. Tokens are the
// token kinds among the amounts.
type AgentSession struct {
	ID                     string        `json:"id"`
	Host                   *string       `json:"host"`
	FirstSeenTS            time.Time     `json:"first_seen_ts"`
	UsageReportedTS        *time.Time    `json:"usage_reported_ts"`
	MessageCount           int           `json:"message_count"`
	Tokens                 *Tokens       `json:"tokens"`
	TokensOutsideWorklogs  *Tokens       `json:"tokens_outside_worklogs"`
	Amounts                Amounts       `json:"amounts"`
	AmountsOutsideWorklogs Amounts       `json:"amounts_outside_worklogs"`
	Spans                  []SessionSpan `json:"spans"`
}

// SessionWritten is the answer to a usage report.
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

// GetSession reads one agent session with its tokens.
func (c *Client) GetSession(ctx context.Context, id string) (AgentSession, error) {
	var session AgentSession
	if err := c.get(ctx, sessionPath(id, ""), &session); err != nil {
		return AgentSession{}, err
	}
	return session, nil
}

// ReportSessionAmounts replaces what the session spent with the report's.
// The answer's messages give each time in zone. An API released before
// amounts answers 404.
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

// ReportSessionUsage replaces the tokens the session spent with the report's,
// on an API released before amounts. The answer's messages give each time in zone.
func (c *Client) ReportSessionUsage(ctx context.Context, id string, report SessionUsageReport, zone DayZone) (SessionWritten, error) {
	if report.Messages == nil {
		report.Messages = []MessageTokens{}
	}
	var written SessionWritten
	if err := c.send(ctx, http.MethodPut, withQuery(sessionPath(id, "usage"), zoneQuery(zone)), report, &written); err != nil {
		return SessionWritten{}, err
	}
	return written, nil
}
