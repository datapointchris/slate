package api

import (
	"context"
	"net/url"
)

// SharedPathsPlan is one initiative in a cut, with who holds it and how much of the tree its
// open issues name. Holder is nil where no live claim holds it.
type SharedPathsPlan struct {
	Number            int     `json:"number"`
	Name              string  `json:"name"`
	Holder            *string `json:"holder"`
	IssuesNamingPaths int     `json:"issues_naming_paths"`
	Paths             int     `json:"paths"`
}

// SharedPathsPair is two initiatives of a cut, the lower number first, and each <repo>:<path>
// their open issues share in either direction.
type SharedPathsPair struct {
	Initiatives [2]int   `json:"initiatives"`
	Paths       []string `json:"paths"`
}

// SharedPaths is a cut of the active initiatives, the claimed first, and each pair in it that
// shares a path. Pursuit is nil and NextInOrder set for the default cut.
type SharedPaths struct {
	Pursuit     *PursuitSummary   `json:"pursuit"`
	NextInOrder *int              `json:"next_in_order"`
	Plans       []SharedPathsPlan `json:"plans"`
	Pairs       []SharedPathsPair `json:"pairs"`
}

// GetSharedPaths reads which plans in a cut change the same files: the default cut where
// pursuit is empty, else that pursuit's active initiatives.
func (c *Client) GetSharedPaths(ctx context.Context, pursuit string) (SharedPaths, error) {
	query := url.Values{}
	if pursuit != "" {
		query.Set("pursuit", pursuit)
	}
	var read SharedPaths
	err := c.get(ctx, withQuery("/initiatives/shared-paths", query), &read)
	return read, err
}
