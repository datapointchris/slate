package api

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"time"
)

// QueueSteps is what --step accepts, in the order a piece of work moves
// through them: every worklog step, with discuss for an idea and decide for a
// decision issue.
var QueueSteps = []string{"discuss", "shape", "design", "preflight", "decide", "build", "retro"}

// QueueFilter narrows the queue. Step keeps one step's rows.
type QueueFilter struct {
	ReadyFilter
	Step string
	// For reads one record's work and everything it transitively waits on, when set.
	For int
}

// PathOverlap is held work changing paths a row changes. Kind is initiative
// for a claimed plan, whose every open issue counts, and issue for one claimed
// issue. Each path is <repo>:<path>, every distinct path either side's meets.
type PathOverlap struct {
	Number    int       `json:"number"`
	Kind      string    `json:"kind"`
	Title     string    `json:"title"`
	Holder    string    `json:"holder"`
	ExpiresTS time.Time `json:"expires_ts"`
	Paths     []string  `json:"paths"`
}

// ReadyOverlap is another free ready issue changing paths a free issue's row
// changes. Nobody holds either, so taking both at once collides.
type ReadyOverlap struct {
	Number int      `json:"number"`
	Title  string   `json:"title"`
	Paths  []string `json:"paths"`
}

// QueueScore is the placed score a queue row sorts at, nil for an unscored
// slot, which sorts after every scored one, oldest first. Band is the band of
// the record's effective score now, which moves before the row's place does.
// ScoreInheritedFrom names the record whose score it took, where that is not
// its own.
type QueueScore struct {
	Score              *float64 `json:"score"`
	Band               string   `json:"band"`
	ScoreInheritedFrom *int     `json:"score_inherited_from"`
}

// QueueRow is one record in the queue, of any kind. Priority is an issue's
// effective priority, else the record's own, and orders nothing. PlacedBy names what set its place, one hop back, as docs/issues.md
// spells the API's placed_by, and is nil where an API older than this CLI
// answered none. RaisedBy is the record that raised it, where one did.
// Holder is set on a claimed row, and HeldThrough is the initiative
// whose claim holds it where the row's own claim does not. Record holds
// whichever of Issue, Initiative and Idea Kind names, and the other two are nil.
type QueueRow struct {
	Kind   string `json:"kind"`
	Number int    `json:"number"`
	Title  string `json:"title"`
	Step   string `json:"step"`
	QueueScore
	Priority      int            `json:"priority"`
	Pinned        bool           `json:"pinned"`
	PlacedBy      *string        `json:"placed_by"`
	RaisedBy      *int           `json:"raised_by"`
	Holder        *string        `json:"holder"`
	HeldThrough   *int           `json:"held_through"`
	Overlaps      []PathOverlap  `json:"overlaps"`
	ReadyOverlaps []ReadyOverlap `json:"ready_overlaps"`
	Unblocks      []int          `json:"unblocks"`
	Round         *int           `json:"round,omitempty"`
	Record        any            `json:"record"`
	Issue         *Issue         `json:"-"`
	Initiative    *Initiative    `json:"-"`
	Idea          *Idea          `json:"-"`
}

// UnmarshalJSON decodes `record` into the read its `kind` names.
func (r *QueueRow) UnmarshalJSON(data []byte) error {
	type fields QueueRow
	var envelope struct {
		fields
		Record json.RawMessage `json:"record"`
	}
	if err := json.Unmarshal(data, &envelope); err != nil {
		return err
	}
	*r = QueueRow(envelope.fields)
	switch r.Kind {
	case RecordKindIssue:
		r.Issue = &Issue{}
		r.Record = r.Issue
	case RecordKindInitiative:
		r.Initiative = &Initiative{}
		r.Record = r.Initiative
	case RecordKindIdea:
		r.Idea = &Idea{}
		r.Record = r.Idea
	default:
		return fmt.Errorf("queue row #%d is of kind %q, which this CLI does not know", r.Number, r.Kind)
	}
	return json.Unmarshal(envelope.Record, r.Record)
}

// Queue is the unheld work in the order to take it, first row next, and the
// held work apart, by holder.
type Queue struct {
	Queue   []QueueRow `json:"queue"`
	Claimed []QueueRow `json:"claimed"`
}

// Rows is every row the read answers: the unheld in order, then the held.
func (q Queue) Rows() []QueueRow { return slices.Concat(q.Queue, q.Claimed) }

// What set a row's place, one hop back, as the API's placed_by names it.
const (
	PlacedByOwn        = "own"
	PlacedByPin        = "pin"
	PlacedByInitiative = "initiative"
	PlacedByParent     = "parent"
	PlacedByWaiter     = "waiter"
)

// PlacedByNames is every value of placed_by, in the API's order.
var PlacedByNames = []string{PlacedByOwn, PlacedByPin, PlacedByInitiative, PlacedByParent, PlacedByWaiter}

// QueueMove is where one move takes a queued row, as the API's rank write
// decides it. Beside is the record the write names, before it to move ahead and
// after it to move behind. Passes is each queued row that ends up on the row's
// other side, nearest first. Refused is why the write would be refused, in the
// API's words, and Beside is then nil.
type QueueMove struct {
	Beside  *int   `json:"beside"`
	Passes  []int  `json:"passes"`
	Refused string `json:"refused"`
}

// QueueRowMoves is a queued row's move ahead of the row above it, and behind
// the row below it.
type QueueRowMoves struct {
	Ahead  QueueMove `json:"ahead"`
	Behind QueueMove `json:"behind"`
}

// QueueBoardRow is one row of GET /queue/board: only what a board draws of a
// record in the queue, and no record body. OwnPriority is the record's own,
// beside its effective Priority. Initiative is an issue's, and Pursuits that
// initiative's for an issue, else the record's own. OpenCount is set on an
// initiative's row alone. ExpiresTS and Waiting are those of the claim holding
// a claimed row. Slot is the record whose slot holds the row's place. Moves is
// where a move ahead or behind takes a queued row, and nil on a claimed row or
// where an API older than this CLI answered none.
type QueueBoardRow struct {
	Kind   string `json:"kind"`
	Number int    `json:"number"`
	Title  string `json:"title"`
	Step   string `json:"step"`
	QueueScore
	Priority    int                `json:"priority"`
	OwnPriority int                `json:"own_priority"`
	Pinned      bool               `json:"pinned"`
	PlacedBy    string             `json:"placed_by"`
	RaisedBy    *int               `json:"raised_by"`
	Holder      *string            `json:"holder"`
	HeldThrough *int               `json:"held_through"`
	Initiative  *InitiativeSummary `json:"initiative"`
	Repos       []string           `json:"repos"`
	Pursuits    []PursuitSummary   `json:"pursuits"`
	OpenCount   *int               `json:"open_count"`
	Overlaps    []PathOverlap      `json:"overlaps"`
	ExpiresTS   *time.Time         `json:"expires_ts"`
	Waiting     *ClaimWait         `json:"waiting"`
	Slot        *int               `json:"slot"`
	Moves       *QueueRowMoves     `json:"moves"`
}

// QueueBoard is every open row of the queue in GET /queue's order, the
// unheld first row next and the held apart by holder, as of ReadTS.
type QueueBoard struct {
	ReadTS  time.Time       `json:"read_ts"`
	Queue   []QueueBoardRow `json:"queue"`
	Claimed []QueueBoardRow `json:"claimed"`
}

// Rows is every row the board answers: the unheld in order, then the held.
func (q QueueBoard) Rows() []QueueBoardRow { return slices.Concat(q.Queue, q.Claimed) }

// GetQueueBoard reads every open row of the queue, slim, for a board that
// polls it. It takes no filter and no limit.
func (c *Client) GetQueueBoard(ctx context.Context, zone DayZone) (QueueBoard, error) {
	var board QueueBoard
	if err := c.get(ctx, withQuery("/queue/board", zoneQuery(zone)), &board); err != nil {
		return QueueBoard{}, err
	}
	return board, nil
}

// GetQueue returns every kind of open work by priority, each row with its
// step, and the held work apart.
func (c *Client) GetQueue(ctx context.Context, filter QueueFilter, zone DayZone) (Queue, error) {
	query := filter.query()
	if filter.Step != "" {
		query.Set("step", filter.Step)
	}
	if filter.For != 0 {
		query.Set("for_record", strconv.Itoa(filter.For))
	}
	setZone(query, zone)
	var queue Queue
	if err := c.get(ctx, withQuery("/queue", query), &queue); err != nil {
		return Queue{}, err
	}
	return queue, nil
}
