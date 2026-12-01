package api

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"time"
)

// The kinds of record that share one number sequence.
const (
	RecordKindIdea       = "idea"
	RecordKindInitiative = "initiative"
	RecordKindIssue      = "issue"
	RecordKindPursuit    = "pursuit"
)

// RecordKinds is what --kind accepts: the kinds of work in the order a record
// moves through them, then the pursuit the work serves.
var RecordKinds = []string{RecordKindIdea, RecordKindInitiative, RecordKindIssue, RecordKindPursuit}

// RecordParts is what every kind's read carries beside its own fields: every
// claim the record has had and every comment on it, oldest first, and its
// documents.
type RecordParts struct {
	Claims    []Claim           `json:"claims"`
	Comments  []Comment         `json:"comments"`
	Documents []DocumentSummary `json:"documents"`
	// RedirectedFrom is each retired number leading to the record, oldest
	// first. An API from before folds sends none.
	RedirectedFrom []RedirectedFrom `json:"redirected_from"`
}

// FollowRedirectsHeader, sent as "true", asks the API to answer a read of a
// retired number with the record it leads to. Without it the read answers 404
// naming that record, which keeps a client that writes by the id a read
// answered from writing to the wrong record. Every write the CLI sends goes by
// the number typed, so it asks on every request.
const FollowRedirectsHeader = "Slate-Follow-Redirects"

// RedirectedFrom is a retired number that leads to a record: why, what the idea
// holding it was called, and since when. A read through it answers the record
// it leads to, so the record's number differs from the one asked for.
type RedirectedFrom struct {
	Number       int       `json:"number"`
	Reason       string    `json:"reason"`
	FormerKind   string    `json:"former_kind"`
	FormerTitle  string    `json:"former_title"`
	RedirectedTS time.Time `json:"redirected_ts"`
	// Sentence says it whole, as `#4086 was folded into initiative #2356 on
	// 2026-11-24`, dated in the zone the read named.
	Sentence string `json:"sentence"`
}

// RedirectOf is the redirect in from that led asked to the record, or nil
// where asked is the record's own number.
func RedirectOf(from []RedirectedFrom, asked int) *RedirectedFrom {
	for i := range from {
		if from[i].Number == asked {
			return &from[i]
		}
	}
	return nil
}

// Record is the read of any record by its number. Kind says which of Idea,
// Initiative, Issue and Pursuit holds it, and the others are nil.
type Record struct {
	Kind       string
	Number     int
	Idea       *IdeaDetail
	Initiative *InitiativeDetail
	Issue      *IssueDetail
	Pursuit    *PursuitDetail
}

// Parts is what every kind's read carries beside its own fields, from
// whichever kind holds the record.
func (r Record) Parts() RecordParts {
	switch {
	case r.Idea != nil:
		return r.Idea.RecordParts
	case r.Initiative != nil:
		return r.Initiative.RecordParts
	case r.Issue != nil:
		return r.Issue.RecordParts
	case r.Pursuit != nil:
		return r.Pursuit.RecordParts
	}
	return RecordParts{}
}

// UnmarshalJSON decodes `record` into the read its `kind` names, so a caller
// never decodes one kind's fields as another's.
func (r *Record) UnmarshalJSON(data []byte) error {
	var envelope struct {
		Kind   string          `json:"kind"`
		Number int             `json:"number"`
		Record json.RawMessage `json:"record"`
	}
	if err := json.Unmarshal(data, &envelope); err != nil {
		return err
	}
	*r = Record{Kind: envelope.Kind, Number: envelope.Number}
	var target any
	switch envelope.Kind {
	case RecordKindIdea:
		r.Idea = &IdeaDetail{}
		target = r.Idea
	case RecordKindInitiative:
		r.Initiative = &InitiativeDetail{}
		target = r.Initiative
	case RecordKindIssue:
		r.Issue = &IssueDetail{}
		target = r.Issue
	case RecordKindPursuit:
		r.Pursuit = &PursuitDetail{}
		target = r.Pursuit
	default:
		return fmt.Errorf("record #%d is of kind %q, which this CLI does not know", envelope.Number, envelope.Kind)
	}
	return json.Unmarshal(envelope.Record, target)
}

// GetRecord returns the record holding a number, whatever its kind.
func (c *Client) GetRecord(ctx context.Context, ref string, zone DayZone) (Record, error) {
	var record Record
	if err := c.get(ctx, withQuery("/records/"+url.PathEscape(ref), zoneQuery(zone)), &record); err != nil {
		return Record{}, err
	}
	return record, nil
}

// RecordListed is one record of any kind in a list across kinds. Status is nil
// for an idea, which has none.
type RecordListed struct {
	Number    int       `json:"number"`
	Kind      string    `json:"kind"`
	Title     string    `json:"title"`
	Status    *string   `json:"status"`
	Priority  int       `json:"priority"`
	CreatedTS time.Time `json:"created_ts"`
}

// RecordFilter narrows a list across kinds. A zero field narrows nothing.
type RecordFilter struct {
	Search string
	Kind   string
}

// ListRecords returns records of every kind and status whose title or
// description holds every word of the search: unclosed first, then the most
// urgent, then the newest.
func (c *Client) ListRecords(ctx context.Context, filter RecordFilter, limit *int) ([]RecordListed, error) {
	query := url.Values{}
	if filter.Search != "" {
		query.Set("search", filter.Search)
	}
	if filter.Kind != "" {
		query.Set("kind", filter.Kind)
	}
	applyLimit(query, limit)
	var records []RecordListed
	if err := c.get(ctx, withQuery("/records", query), &records); err != nil {
		return nil, err
	}
	return records, nil
}

// RecordChange is one write to a record or to a row hanging off it, as the
// audit trail stored it. TableName and RecordID name the row written by its
// table's own key. A row imported from another tracker keeps the table name,
// key and actor it was written with.
type RecordChange struct {
	ID        int                     `json:"id"`
	ChangedTS time.Time               `json:"changed_ts"`
	TableName string                  `json:"table_name"`
	RecordID  string                  `json:"record_id"`
	Operation string                  `json:"operation"`
	Changes   map[string]ColumnChange `json:"changes"`
	Actor     *string                 `json:"actor"`
	RequestID *string                 `json:"request_id"`
	JobRunID  *string                 `json:"job_run_id"`
	// Traceparent and Baggage are the W3C headers of the span that wrote it.
	Traceparent *string `json:"traceparent"`
	Baggage     *string `json:"baggage"`
	// FlowID is the flow the write was made under.
	FlowID *string `json:"flow_id"`
	// SessionID is the agent session that wrote it, nil for a person's own
	// write. JobRunID is upkeep/<pass> on an upkeep pass's write.
	SessionID *string `json:"session_id"`
	// IsOwnRow is a write to the record's own row, as the API decides it.
	IsOwnRow bool `json:"is_own_row"`
	// ReferencedNames is the name a person knows a row by, for each column of
	// Changes holding that row's key, on the same sides.
	ReferencedNames map[string]ReferencedName `json:"referenced_names"`
}

// ReferencedName is the name of the row a column's old and new keys name.
type ReferencedName struct {
	Old *string `json:"old"`
	New *string `json:"new"`
}

// ColumnChange is one column's value before and after a write, each as the
// JSON it was stored as. An insert has no Old and a delete no New, which reads
// apart from a side holding null.
type ColumnChange struct {
	Old json.RawMessage `json:"old,omitempty"`
	New json.RawMessage `json:"new,omitempty"`
}

// GetRecordChanges returns every write to a record and to each row hanging off
// it, newest first, so a limit keeps the latest.
func (c *Client) GetRecordChanges(ctx context.Context, number int, limit *int) ([]RecordChange, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var changes []RecordChange
	if err := c.get(ctx, withQuery(fmt.Sprintf("/records/%d/changes", number), query), &changes); err != nil {
		return nil, err
	}
	return changes, nil
}
