package api

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"strconv"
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

// Bands is every band of a score, the fastest payback first, as --band takes
// them and the views name and color rows by them.
var Bands = []string{"week", "month", "quarter", "longer", "no_benefit", "unscored"}

// Record is the read of any record by its number. Kind says which of Idea,
// Initiative, Issue and Pursuit holds it, and the others are nil. Score is nil
// on a pursuit and on a closed or shelved record. Estimate is nil on a pursuit,
// on a record no estimate was written for, and from an API that predates both.
// AskedAs is the retired number a read followed to the record, and nil where
// the number asked for is the record's own.
type Record struct {
	Kind       string
	Number     int
	AskedAs    *int
	Idea       *IdeaDetail
	Initiative *InitiativeDetail
	Issue      *IssueDetail
	Pursuit    *PursuitDetail
	Score      *RecordScore
	Estimate   *RecordEstimates
}

// Parts is what every kind's read carries beside its own fields, from
// whichever kind holds the record.
func (r Record) Parts() RecordParts {
	switch {
	case r.Idea != nil:
		return RecordParts{Claims: r.Idea.Claims, Comments: r.Idea.Comments, Documents: r.Idea.Documents, RedirectedFrom: r.Idea.RedirectedFrom}
	case r.Initiative != nil:
		return RecordParts{Claims: r.Initiative.Claims, Comments: r.Initiative.Comments, Documents: r.Initiative.Documents, RedirectedFrom: r.Initiative.RedirectedFrom}
	case r.Issue != nil:
		return RecordParts{Claims: r.Issue.Claims, Comments: r.Issue.Comments, Documents: r.Issue.Documents, RedirectedFrom: r.Issue.RedirectedFrom}
	case r.Pursuit != nil:
		return RecordParts{Claims: r.Pursuit.Claims, Comments: r.Pursuit.Comments, Documents: r.Pursuit.Documents, RedirectedFrom: r.Pursuit.RedirectedFrom}
	}
	return RecordParts{}
}

// UnmarshalJSON decodes `record` into the read its `kind` names, so a caller
// never decodes one kind's fields as another's.
func (r *Record) UnmarshalJSON(data []byte) error {
	var envelope struct {
		Kind     string           `json:"kind"`
		Number   int              `json:"number"`
		AskedAs  *int             `json:"asked_as"`
		Record   json.RawMessage  `json:"record"`
		Score    *RecordScore     `json:"score"`
		Estimate *RecordEstimates `json:"estimate"`
	}
	if err := json.Unmarshal(data, &envelope); err != nil {
		return err
	}
	*r = Record{Kind: envelope.Kind, Number: envelope.Number, AskedAs: envelope.AskedAs, Score: envelope.Score, Estimate: envelope.Estimate}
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

// GetRecord returns the record holding a number, whatever its kind. Its
// resource answer carries the record's latest `changes`.
func (c *Client) GetRecord(ctx context.Context, ref string, zone DayZone, changes *int) (Record, error) {
	var record Record
	if err := c.Get(ctx, withQuery("/records/"+url.PathEscape(ref), changesQuery(zoneQuery(zone), changes)), &record); err != nil {
		return Record{}, err
	}
	return record, nil
}

// MostRecordsInABatch is the most numbers that one batch read takes: maxItems on its `number` in
// openapi.json, which slate's MOST_NUMBERS sets. TestMostRecordsInABatchIsTheAPIsBound holds the two level.
const MostRecordsInABatch = 100

// RecordBatch is a batch read's answer: each record that answered, in the order
// asked, each number that holds no record, and each whose record failed to
// compose, with the error its read of one would have answered.
type RecordBatch struct {
	Items   []Record             `json:"items"`
	Missing []int                `json:"missing"`
	Failed  []RecordBatchFailure `json:"failed"`
}

// GetRecords reads the records holding up to MostRecordsInABatch numbers in one
// request, following each retired number to the record it leads to. Its
// resource answer is each record's resource, each cut to the fields selected.
func (c *Client) GetRecords(ctx context.Context, numbers []int, zone DayZone, changes *int) (RecordBatch, error) {
	query := changesQuery(zoneQuery(zone), changes)
	for _, number := range numbers {
		query.Add("number", strconv.Itoa(number))
	}
	var batch RecordBatch
	if err := c.Get(ctx, withQuery("/records/batch", query), &batch); err != nil {
		return RecordBatch{}, err
	}
	return batch, nil
}

// RecordFilter narrows a list across kinds. A zero field narrows nothing.
type RecordFilter struct {
	Search string
	Kind   string
}

// ListRecords returns records of every kind and status whose title or
// description holds every word of the search: unclosed first, then the highest
// placed score, then the newest.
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
	if err := c.Get(ctx, withQuery("/records", query), &records); err != nil {
		return nil, err
	}
	return records, nil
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
	if err := c.Get(ctx, withQuery(fmt.Sprintf("/records/%d/changes", number), query), &changes); err != nil {
		return nil, err
	}
	return changes, nil
}
