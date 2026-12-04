package api

import (
	"context"
)

// ReadRepoBoard reads every repo's counts, closes and ready issues, its calendar
// in zone.
func (c *Client) ReadRepoBoard(ctx context.Context, zone DayZone) (RepoBoard, error) {
	var board RepoBoard
	if err := c.Get(ctx, withQuery("/repos/board", zoneQuery(zone)), &board); err != nil {
		return RepoBoard{}, err
	}
	return board, nil
}
