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

// ScoreFactor is one factor of a score: its log2 value, the weight the weights
// in force give it, and their product.
type ScoreFactor struct {
	Name     string  `json:"name"`
	Value    float64 `json:"value"`
	Weight   float64 `json:"weight"`
	Weighted float64 `json:"weighted"`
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

// RecordScore is a record's score and how it was reached. Score is its own,
// nil while no benefit is judged. EffectiveScore is where the order would place
// it, and InheritedFrom names the record whose score it took where that is not
// its own. Band is the band of its own score, and EffectiveBand that of its
// effective one. Cost and Spent are in Unit, the unit in force.
type RecordScore struct {
	OwnBenefitAndCost
	BenefitReason  *string       `json:"benefit_reason"`
	Unit           string        `json:"unit"`
	Score          *float64      `json:"score"`
	EffectiveScore *float64      `json:"effective_score"`
	EffectiveBand  string        `json:"effective_band"`
	InheritedFrom  *int          `json:"inherited_from"`
	Band           string        `json:"band"`
	Rate           *float64      `json:"rate"`
	Spent          float64       `json:"spent"`
	Factors        []ScoreFactor `json:"factors"`
	PlacedScore    *float64      `json:"placed_score"`
	PlacedTS       *time.Time    `json:"placed_ts"`
	Note           string        `json:"note"`
}

// KindEstimate is one declared kind's p10, p50 and p90, and how many of the
// records like it spent any of it.
type KindEstimate struct {
	Kind          string  `json:"kind"`
	P10           float64 `json:"p10"`
	P50           float64 `json:"p50"`
	P90           float64 `json:"p90"`
	RecordsWithIt int     `json:"records_with_it"`
}

// Estimate is one estimate of a record's cost, drawn from the completed records
// like it. Where the API found too few of them, TooLittleHistory is true,
// every percentile is nil, and Kinds is empty.
type Estimate struct {
	ID               int            `json:"id"`
	First            bool           `json:"first"`
	EstimatedTS      time.Time      `json:"estimated_ts"`
	RecordKind       string         `json:"record_kind"`
	Unit             string         `json:"unit"`
	WeightsID        *int           `json:"weights_id"`
	RecordsLikeIt    int            `json:"records_like_it"`
	LikeNumbers      []int          `json:"like_numbers"`
	TooLittleHistory bool           `json:"too_little_history"`
	CostP10          *float64       `json:"cost_p10"`
	CostP50          *float64       `json:"cost_p50"`
	CostP90          *float64       `json:"cost_p90"`
	Kinds            []KindEstimate `json:"kinds"`
}

// RecordEstimates is a record's first estimate, which stays, its latest, which
// a score reads, and how many it has.
type RecordEstimates struct {
	First  Estimate `json:"first"`
	Latest Estimate `json:"latest"`
	Count  int      `json:"count"`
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
	if err := c.get(ctx, withQuery("/records/"+url.PathEscape(ref), zoneQuery(zone)), &record); err != nil {
		return Record{}, err
	}
	return record, nil
}

// RecordListed is one record of any kind in a list across kinds. Status is nil
// for an idea, which has none. PlacedScore is what the list sorts by, nil where
// no upkeep pass placed the record.
type RecordListed struct {
	Number      int       `json:"number"`
	Kind        string    `json:"kind"`
	Title       string    `json:"title"`
	Status      *string   `json:"status"`
	Priority    int       `json:"priority"`
	PlacedScore *float64  `json:"placed_score"`
	CreatedTS   time.Time `json:"created_ts"`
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
