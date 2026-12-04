package api

import (
	"context"
	"net/url"
)

// The states a board issue's State holds, beside IssueStatusCompleted and
// IssueStatusCanceled.
const (
	BoardStateRunning      = "running"
	BoardStateWaiting      = "waiting"
	BoardStateBlocked      = "blocked"
	BoardStateOpenChildren = "open_children"
)

// BoardCounts is a row's issues. States partitions IssueCount, and OpenCount is
// those neither completed nor canceled.
type BoardCounts struct {
	IssueCount int              `json:"issue_count"`
	OpenCount  int              `json:"open_count"`
	States     IssueStateCounts `json:"states"`
	Closes     BoardCloses      `json:"closes"`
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
	if err := c.Get(ctx, withQuery("/initiatives/board", query), &board); err != nil {
		return InitiativeBoard{}, err
	}
	return board, nil
}

// ReadInitiativeBoardText reads the long text of the initiatives the board
// lists at a status, apart so a board's poll never carries it.
func (c *Client) ReadInitiativeBoardText(ctx context.Context, initiativeStatus string) (InitiativeBoardText, error) {
	var text InitiativeBoardText
	if err := c.Get(ctx, withQuery("/initiatives/board/text", boardQuery(initiativeStatus)), &text); err != nil {
		return InitiativeBoardText{}, err
	}
	return text, nil
}
