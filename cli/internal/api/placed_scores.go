package api

import (
	"context"
	"time"
)

// GetPlacedScoreDays reads each open record's placed score at the end of each day from since
// to now, the days read in zone.
func (c *Client) GetPlacedScoreDays(ctx context.Context, since time.Time, zone DayZone) (PlacedScoreDays, error) {
	query := zoneQuery(zone)
	applyWindow(query, Window{Since: since})
	var read PlacedScoreDays
	err := c.Get(ctx, withQuery("/records/placed-scores", query), &read)
	return read, err
}
