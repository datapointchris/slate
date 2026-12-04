package api

import (
	"context"
	"net/url"
)

// GetSharedPaths reads which plans in a cut change the same files: the default cut where
// pursuit is empty, else that pursuit's active initiatives.
func (c *Client) GetSharedPaths(ctx context.Context, pursuit string) (SharedPaths, error) {
	query := url.Values{}
	if pursuit != "" {
		query.Set("pursuit", pursuit)
	}
	var read SharedPaths
	err := c.Get(ctx, withQuery("/initiatives/shared-paths", query), &read)
	return read, err
}
