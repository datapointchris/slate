package api

import (
	"context"
	"time"
)

// RecordPlacedScores is one record's placed score at the end of each day of a read, nil on a
// day it had none.
type RecordPlacedScores struct {
	Number int        `json:"number"`
	Scores []*float64 `json:"scores"`
}

// PlacedScoreDays is every open record's placed score by day. A day stays a string, because
// time.Time refuses a bare day.
type PlacedScoreDays struct {
	Zone    string               `json:"zone"`
	Days    []string             `json:"days"`
	Records []RecordPlacedScores `json:"records"`
}

// GetPlacedScoreDays reads each open record's placed score at the end of each day from since
// to now, the days read in zone.
func (c *Client) GetPlacedScoreDays(ctx context.Context, since time.Time, zone DayZone) (PlacedScoreDays, error) {
	query := zoneQuery(zone)
	applyWindow(query, Window{Since: since})
	var read PlacedScoreDays
	err := c.get(ctx, withQuery("/records/placed-scores", query), &read)
	return read, err
}
