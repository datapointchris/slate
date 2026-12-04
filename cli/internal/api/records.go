package api

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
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

// OwnBenefitAndCost is the record's own judged benefit, and the cost that its
// own score divides that benefit by. BenefitUnit names the unit of the judged
// benefit. Cost is what is left to spend in the unit in force, and CostBasis
// names the edge case that set it. Where BenefitUnit differs from the unit in
// force, the record is unscored, so Cost and CostBasis are nil.
type OwnBenefitAndCost struct {
	BenefitPerWeek *float64 `json:"benefit_per_week"`
	BenefitUnit    *string  `json:"benefit_unit"`
	Cost           *float64 `json:"cost"`
	CostBasis      *string  `json:"cost_basis"`
}

// Record is the read of any record by its number. Kind says which of Idea,
// Initiative, Issue and Pursuit holds it, and the others are nil. Score is nil
// on a pursuit and on a closed or shelved record. Estimate is nil on a pursuit,
// on a record no estimate was written for, and from an API that predates both.
type Record struct {
	Kind       string
	Number     int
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
		return RecordParts{r.Idea.Claims, r.Idea.Comments, r.Idea.Documents, r.Idea.RedirectedFrom}
	case r.Initiative != nil:
		return RecordParts{r.Initiative.Claims, r.Initiative.Comments, r.Initiative.Documents, r.Initiative.RedirectedFrom}
	case r.Issue != nil:
		return RecordParts{r.Issue.Claims, r.Issue.Comments, r.Issue.Documents, r.Issue.RedirectedFrom}
	case r.Pursuit != nil:
		return RecordParts{r.Pursuit.Claims, r.Pursuit.Comments, r.Pursuit.Documents, r.Pursuit.RedirectedFrom}
	}
	return RecordParts{}
}

// UnmarshalJSON decodes `record` into the read its `kind` names, so a caller
// never decodes one kind's fields as another's.
func (r *Record) UnmarshalJSON(data []byte) error {
	var envelope struct {
		Kind     string           `json:"kind"`
		Number   int              `json:"number"`
		Record   json.RawMessage  `json:"record"`
		Score    *RecordScore     `json:"score"`
		Estimate *RecordEstimates `json:"estimate"`
	}
	if err := json.Unmarshal(data, &envelope); err != nil {
		return err
	}
	*r = Record{Kind: envelope.Kind, Number: envelope.Number, Score: envelope.Score, Estimate: envelope.Estimate}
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
	if err := c.Get(ctx, withQuery("/records/"+url.PathEscape(ref), zoneQuery(zone)), &record); err != nil {
		return Record{}, err
	}
	return record, nil
}

// ScoreStanding is where the score places a record now. PlacedScore is the
// one an upkeep finish placed it at, which the queue sorts its slot by.
// EffectiveScore and EffectiveBand are its effective score now and that
// score's band. ScoreInheritedFrom names the record whose score it took, where
// that is not its own, and then its own benefit and cost can be nil. Cost
// counts in CostUnit, the unit in force. A closed record reads unscored and nil
// for all but PlacedScore.
type ScoreStanding struct {
	OwnBenefitAndCost
	PlacedScore        *float64 `json:"placed_score"`
	EffectiveScore     *float64 `json:"effective_score"`
	EffectiveBand      string   `json:"effective_band"`
	ScoreInheritedFrom *int     `json:"score_inherited_from"`
	CostUnit           *string  `json:"cost_unit"`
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
