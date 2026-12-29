package api

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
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
	// Limit caps the queue, never the claimed work, when set.
	Limit *int
}

// QueueScore is the placed score a queue row sorts at, nil for an unscored
// slot, which sorts after every scored slot outside a roadmap's current
// phase, oldest first. Band is the band of
// the record's effective score now, which moves before the row's place does.
// ScoreInheritedFrom names the record whose score it took, where that is not
// its own.
type QueueScore struct {
	Score              *float64 `json:"score"`
	Band               string   `json:"band"`
	ScoreInheritedFrom *int     `json:"score_inherited_from"`
}

// QueueRow is one record in the queue, of any kind. PlacedBy names what set its place, one hop back, as docs/issues.md
// spells the API's placed_by, and is nil where an API older than this CLI
// answered none. RaisedBy is the record that raised it, where one did.
// Holder is set on a claimed row, and HeldThrough is the initiative
// whose claim holds it where the row's own claim does not. AlsoInClaimedPlans
// names, on a row a For read queues, each other claimed initiative whose plan
// holds it too. Record holds whichever of Issue, Initiative and Idea Kind
// names, and the other two are nil.
type QueueRow struct {
	Kind   string `json:"kind"`
	Number int    `json:"number"`
	Title  string `json:"title"`
	Step   string `json:"step"`
	QueueScore
	Pinned             bool           `json:"pinned"`
	PlacedBy           *string        `json:"placed_by"`
	RaisedBy           *int           `json:"raised_by"`
	Holder             *string        `json:"holder"`
	HeldThrough        *int           `json:"held_through"`
	Overlaps           []PathOverlap  `json:"overlaps"`
	ReadyOverlaps      []ReadyOverlap `json:"ready_overlaps"`
	Unblocks           []int          `json:"unblocks"`
	Round              *int           `json:"round,omitempty"`
	AlsoInClaimedPlans []int          `json:"also_in_claimed_plans"`
	Record             any            `json:"record"`
	Issue              *Issue         `json:"-"`
	Initiative         *Initiative    `json:"-"`
	Idea               *Idea          `json:"-"`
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

// Queue is the read of the queue: every unheld row in order, then the held ones. Each row's
// record decodes by its kind, which the API's discriminated rows name.
type Queue struct {
	Queue   []QueueRow `json:"queue"`
	Claimed []QueueRow `json:"claimed"`
	// Listed says how many unheld rows match beyond the read, as its page walk counted them.
	Listed Listed `json:"-"`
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
	PlacedByRoadmap    = "roadmap"
)

// PlacedByNames is every value of placed_by, in the API's order.
var PlacedByNames = []string{PlacedByOwn, PlacedByPin, PlacedByInitiative, PlacedByParent, PlacedByWaiter, PlacedByRoadmap}

// BoardRows is every row the board answers: the unheld in order, then the held.
func BoardRows(q QueueBoard) []QueueBoardRow { return slices.Concat(q.Queue, q.Claimed) }

// GetQueueBoard reads every open row of the queue, slim, for a board that
// polls it. It takes no filter and no limit.
func (c *Client) GetQueueBoard(ctx context.Context, zone DayZone) (QueueBoard, error) {
	var board QueueBoard
	if err := c.Get(ctx, withQuery("/queue/board", zoneQuery(zone)), &board); err != nil {
		return QueueBoard{}, err
	}
	return board, nil
}

// GetQueue returns every kind of open work by score, each row with its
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
	listed, err := c.readPages(ctx, "/queue", query, filter.Limit, "queue", &queue)
	if err != nil {
		return Queue{}, err
	}
	queue.Listed = listed
	return queue, nil
}
