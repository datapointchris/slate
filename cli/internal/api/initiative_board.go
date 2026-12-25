package api

import (
	"context"
	"net/url"
)

// The states a board issue's State holds, beside IssueStatusCompleted and
// IssueStatusCanceled.
const (
	BoardStateRunning       = "running"
	BoardStateWaiting       = "waiting"
	BoardStateBlocked       = "blocked"
	BoardStateOpenChildren  = "open_children"
	BoardStateAwaitingEvent = "awaiting_event"
)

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
