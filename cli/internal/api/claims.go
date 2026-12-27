package api

import (
	"context"
	"net/http"
	"net/url"
	"time"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// The states a claim reads as, derived by the API on every read. A live claim
// holds its record, an expired one ran out unended and frees it, and an ended
// one is history.
const (
	ClaimStateLive    = "live"
	ClaimStateExpired = "expired"
	ClaimStateEnded   = "ended"
	ClaimStateAll     = "all"
)

// ClaimStates is what `claims list --state` accepts.
var ClaimStates = []string{ClaimStateLive, ClaimStateExpired, ClaimStateEnded, ClaimStateAll}

// ClaimLease says who holds a claim, for how long, where they work, and the
// step the worklog it opens performs. A zero Minutes takes the API's default.
type ClaimLease struct {
	Holder    string  `json:"holder"`
	Minutes   int     `json:"minutes,omitempty"`
	Session   *string `json:"session,omitempty"`
	Host      *string `json:"host,omitempty"`
	Directory *string `json:"directory,omitempty"`
	Step      *string `json:"step,omitempty"`
}

type claimHoldInput struct {
	Record string `json:"record"`
	ClaimLease
}

type claimHoldNextInput struct {
	ClaimLease
	ReadyFilter
}

// ClaimFilter narrows a list of claims. A zero field narrows nothing, and an
// empty State reads the API's default, the live ones.
type ClaimFilter struct {
	Holder string
	Record string
	State  string
	// ChangedSince keeps the claims that read differently than they did then. Zero keeps all.
	ChangedSince time.Time
}

func claimPath(record, action string) string {
	return "/claims/" + url.PathEscape(record) + "/" + action
}

// ListClaims returns claims, latest started first.
func (c *Client) ListClaims(ctx context.Context, filter ClaimFilter, limit *int) ([]ClaimOnRecord, error) {
	query := url.Values{}
	for name, value := range map[string]string{"holder": filter.Holder, "record": filter.Record, "state": filter.State} {
		if value != "" {
			query.Set(name, value)
		}
	}
	applyChangedSince(query, filter.ChangedSince)
	applyLimit(query, limit)
	ctx, answered := transport.KeepAnsweredHeader(ctx)
	var claims []ClaimOnRecord
	if err := c.Get(ctx, withQuery("/claims", query), &claims); err != nil {
		return nil, err
	}
	if err := changedSinceHonored(filter.ChangedSince, answered); err != nil {
		return nil, err
	}
	return claims, nil
}

// HoldClaim takes a claim on one record of any kind, refused only by another
// holder's live claim. The zone dates the deferral the answer warns about.
func (c *Client) HoldClaim(ctx context.Context, record string, lease ClaimLease, zone DayZone) (ClaimWritten, error) {
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery("/claims", zoneQuery(zone)), claimHoldInput{record, lease}, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// HoldNextClaim holds the head of the queue's build step in one request, so two
// callers asking at once never hold the same issue.
func (c *Client) HoldNextClaim(ctx context.Context, lease ClaimLease, filter ReadyFilter, zone DayZone) (ClaimWritten, error) {
	var written ClaimWritten
	path := withQuery("/claims/next", zoneQuery(zone))
	if err := c.Send(ctx, http.MethodPost, path, claimHoldNextInput{lease, filter}, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// ExtendClaim moves the holder's claim on record to minutes from now. The
// answer's messages give each time in zone.
func (c *Client) ExtendClaim(ctx context.Context, record, holder string, minutes int, zone DayZone) (ClaimWritten, error) {
	body := struct {
		Holder  string `json:"holder"`
		Minutes int    `json:"minutes,omitempty"`
	}{holder, minutes}
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(claimPath(record, "extend"), zoneQuery(zone)), body, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// WaitOnClaim marks the holder's claim on record as waiting on waitingOn, of
// kind. The claim still holds its record. An empty kind is left out, so the
// API stores the wait as unstated.
func (c *Client) WaitOnClaim(ctx context.Context, record, holder, waitingOn, kind string, zone DayZone) (ClaimWritten, error) {
	body := struct {
		Holder    string `json:"holder"`
		WaitingOn string `json:"waiting_on"`
		Kind      string `json:"kind,omitempty"`
	}{holder, waitingOn, kind}
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(claimPath(record, "wait"), zoneQuery(zone)), body, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// ResumeClaim ends the wait on the holder's claim on record, and puts the
// place's session back in the claim's worklog.
func (c *Client) ResumeClaim(ctx context.Context, record, holder string, place AgentPlace, zone DayZone) (ClaimWritten, error) {
	body := struct {
		Holder string `json:"holder"`
		AgentPlace
	}{holder, place}
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(claimPath(record, "resume"), zoneQuery(zone)), body, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// ClaimAdvanceInput moves the holder's claim to a new worklog of Step. Minutes
// is how long the claim holds again where it had run out, and a zero takes the
// API's default. The place's session moves into the new worklog.
type ClaimAdvanceInput struct {
	Holder  string `json:"holder"`
	Step    string `json:"step"`
	Minutes int    `json:"minutes,omitempty"`
	AgentPlace
}

// AdvanceClaim ends the worklog the holder's claim on record is on, opens one
// of the next step following it, and moves the claim and the session there, in
// one transaction.
func (c *Client) AdvanceClaim(ctx context.Context, record string, in ClaimAdvanceInput, zone DayZone) (ClaimWritten, error) {
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(claimPath(record, "advance"), zoneQuery(zone)), in, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// ClaimAdoptInput takes over FromSession's claim, for Holder and the place's
// session. A nil Step takes the step of the claim's open worklog.
type ClaimAdoptInput struct {
	Holder      string  `json:"holder"`
	FromSession string  `json:"from_session"`
	Step        *string `json:"step,omitempty"`
	Minutes     int     `json:"minutes,omitempty"`
	AgentPlace
}

// AdoptClaim ends FromSession's claim on record as adopted, and holds the
// record for Holder at the same step, in one transaction.
func (c *Client) AdoptClaim(ctx context.Context, record string, in ClaimAdoptInput, zone DayZone) (ClaimWritten, error) {
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(claimPath(record, "adopt"), zoneQuery(zone)), in, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}

// ReleaseClaim ends the record's claim as released by releasedBy. Its
// worklog's step stays unchecked unless stepFinished says the holder finished
// it. The answer's messages give each time in zone.
func (c *Client) ReleaseClaim(ctx context.Context, record, releasedBy string, stepFinished bool, zone DayZone) (ClaimWritten, error) {
	body := struct {
		ReleasedBy   string `json:"released_by"`
		StepFinished bool   `json:"step_finished,omitempty"`
	}{releasedBy, stepFinished}
	var written ClaimWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(claimPath(record, "release"), zoneQuery(zone)), body, &written); err != nil {
		return ClaimWritten{}, err
	}
	return written, nil
}
