package api

import (
	"context"
	"net/url"
	"time"
)

// The states a board issue's State holds, beside IssueStatusCompleted and
// IssueStatusCanceled.
const (
	BoardStateRunning      = "running"
	BoardStateWaiting      = "waiting"
	BoardStateBlocked      = "blocked"
	BoardStateOpenChildren = "open_children"
)

// BoardCloses is the issues completed inside each window, ending at the read. A
// canceled issue never counts, and ByDay holds one count per day of the board's Days.
type BoardCloses struct {
	Last24h      int        `json:"last_24h"`
	Last7d       int        `json:"last_7d"`
	Last30d      int        `json:"last_30d"`
	LastClosedTS *time.Time `json:"last_closed_ts"`
	ByDay        []int      `json:"by_day"`
}

// BoardCounts is a row's issues. States partitions IssueCount, and OpenCount is
// those neither completed nor canceled.
type BoardCounts struct {
	IssueCount int              `json:"issue_count"`
	OpenCount  int              `json:"open_count"`
	States     IssueStateCounts `json:"states"`
	Closes     BoardCloses      `json:"closes"`
}

// BoardRollup is the counts and closes over a set of initiatives.
type BoardRollup struct {
	BoardCounts
	InitiativeCount int `json:"initiative_count"`
}

// BoardTier is the rollup of the initiatives at one priority, which orders nothing.
type BoardTier struct {
	BoardRollup
	Priority int `json:"priority"`
}

// BoardBand is the rollup of the initiatives whose effective score is in one band.
type BoardBand struct {
	BoardRollup
	Band string `json:"band"`
}

// BoardRepoCounts is an initiative's issues in one repo, or on none where Repo is nil.
type BoardRepoCounts struct {
	BoardCounts
	Repo *string `json:"repo"`
}

// BoardRepoRollup is every initiative's issues in one repo, or on none where Repo is
// nil. InitiativeCount is the initiatives with a cut there.
type BoardRepoRollup struct {
	BoardRollup
	Repo *string `json:"repo"`
}

// BoardUntouched is the active initiative in a group touched longest ago, and when.
type BoardUntouched struct {
	Number    int       `json:"number"`
	Name      string    `json:"name"`
	TouchedTS time.Time `json:"touched_ts"`
}

// BoardGroupingRollup is the board's initiatives in one pursuit, or carrying one
// tag. Members is the number of each one the board holds in the group, and
// InitiativeCount and the issue counts cover those. Every count in Closes adds the
// issues completed in the group's other initiatives, whatever their status, so one
// completed inside the window still counts. UntouchedLongest is nil where none of the
// members is active.
type BoardGroupingRollup struct {
	BoardRollup
	Members          []int           `json:"members"`
	UntouchedLongest *BoardUntouched `json:"untouched_longest"`
}

// BoardPursuitRollup is the initiatives in one pursuit, or in none where Pursuit is nil.
type BoardPursuitRollup struct {
	BoardGroupingRollup
	Pursuit *PursuitSummary `json:"pursuit"`
}

// BoardTagRollup is the initiatives carrying one tag of their own, or none where Tag is nil.
type BoardTagRollup struct {
	BoardGroupingRollup
	Tag *string `json:"tag"`
}

// BoardIssue is one issue on the board.
type BoardIssue struct {
	Number            int        `json:"number"`
	Title             string     `json:"title"`
	State             string     `json:"state"`
	Type              string     `json:"type"`
	Priority          int        `json:"priority"`
	EffectivePriority int        `json:"effective_priority"`
	Repo              *string    `json:"repo"`
	Holder            *string    `json:"holder"`
	ClosedTS          *time.Time `json:"closed_ts"`
	ScoreStanding
}

// BoardInitiative is one initiative on the board. Issues holds every issue in
// it: the unclosed in queue order, then the closed, latest first. ByRepo cuts
// them by repo, most open first and no repo last, and an initiative with no
// issues has one empty cut on no repo. An API older than the cut answers nil.
// Its steps are the initiative read's. TouchedTS is the latest of when it was
// created, when a claim on it or one of its issues started, and when one of its
// issues closed, and nil from an API older than it.
type BoardInitiative struct {
	BoardCounts
	Number   int    `json:"number"`
	Name     string `json:"name"`
	Status   string `json:"status"`
	Priority int    `json:"priority"`
	// Tags and Pursuits are the initiative's own, and nil from an API older
	// than either.
	Tags []string `json:"tags"`
	InPursuits
	Repos     []string          `json:"repos"`
	PinnedTS  *time.Time        `json:"pinned_ts"`
	PinnedBy  *string           `json:"pinned_by"`
	Claim     *Claim            `json:"claim"`
	CreatedTS time.Time         `json:"created_ts"`
	ClosedTS  *time.Time        `json:"closed_ts"`
	TouchedTS *time.Time        `json:"touched_ts"`
	Issues    []BoardIssue      `json:"issues"`
	ByRepo    []BoardRepoCounts `json:"by_repo"`
	InitiativeSteps
	ScoreStanding
}

// InitiativeBoard is the board as of ReadTS. Days are the calendar days each
// ByDay counts, oldest first, in Zone. Pinned rolls up the initiatives a person
// pinned, and is nil from an API older than it. Bands holds every band of an
// effective score, the fastest payback first, whether or not an initiative is
// in it, each without the pinned ones where Pinned is set, and is nil from an
// API older than it. Tiers rolls them up by priority the same way. Repos rolls up each repo the initiatives' cuts
// name, most open first and no repo last, and is nil from an API older than
// it. Pursuits holds every active pursuit and each other one a counted
// initiative is in, and Tags every tag, each the fewest closes in 30 days first
// and the initiatives in none last. Both are nil from an API older than them.
// Initiatives comes in list order.
type InitiativeBoard struct {
	ReadTS      time.Time            `json:"read_ts"`
	Zone        string               `json:"zone"`
	Days        []string             `json:"days"`
	Totals      BoardRollup          `json:"totals"`
	Pinned      *BoardRollup         `json:"pinned"`
	Bands       []BoardBand          `json:"bands"`
	Tiers       []BoardTier          `json:"tiers"`
	Repos       []BoardRepoRollup    `json:"repos"`
	Pursuits    []BoardPursuitRollup `json:"pursuits"`
	Tags        []BoardTagRollup     `json:"tags"`
	Initiatives []BoardInitiative    `json:"initiatives"`
}

// BoardIssueText is an issue's first paragraph of prose, nil where it has none.
type BoardIssueText struct {
	Number  int     `json:"number"`
	Excerpt *string `json:"excerpt"`
}

// BoardInitiativeText is an initiative's long text.
type BoardInitiativeText struct {
	Number       int              `json:"number"`
	Summary      string           `json:"summary"`
	Description  *string          `json:"description"`
	StatusReason *string          `json:"status_reason"`
	Issues       []BoardIssueText `json:"issues"`
}

// InitiativeBoardText is the long text of the initiatives the board lists.
type InitiativeBoardText struct {
	ReadTS      time.Time             `json:"read_ts"`
	Initiatives []BoardInitiativeText `json:"initiatives"`
}

func boardQuery(initiativeStatus string) url.Values {
	query := url.Values{}
	if initiativeStatus != "" {
		query.Set("status", initiativeStatus)
	}
	return query
}

// ReadInitiativeBoard reads every initiative at a status, with its counts,
// closes and slim issue rows. An empty status takes the API's default, the
// active ones, and zone is the calendar the days are counted in.
func (c *Client) ReadInitiativeBoard(ctx context.Context, initiativeStatus string, zone DayZone) (InitiativeBoard, error) {
	query := boardQuery(initiativeStatus)
	for name, values := range zoneQuery(zone) {
		query[name] = values
	}
	var board InitiativeBoard
	if err := c.get(ctx, withQuery("/initiatives/board", query), &board); err != nil {
		return InitiativeBoard{}, err
	}
	return board, nil
}

// ReadInitiativeBoardText reads the long text of the initiatives the board
// lists at a status, apart so a board's poll never carries it.
func (c *Client) ReadInitiativeBoardText(ctx context.Context, initiativeStatus string) (InitiativeBoardText, error) {
	var text InitiativeBoardText
	if err := c.get(ctx, withQuery("/initiatives/board/text", boardQuery(initiativeStatus)), &text); err != nil {
		return InitiativeBoardText{}, err
	}
	return text, nil
}
