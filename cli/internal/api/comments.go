package api

import (
	"context"
	"net/http"
	"net/url"
	"strconv"
)

// CommentAddInput is the body for POST /comments. Document and Line together
// put it on a line, of the latest version unless Version names another.
type CommentAddInput struct {
	Record   string  `json:"record"`
	Body     string  `json:"body"`
	Document *string `json:"document,omitempty"`
	Version  *int    `json:"version,omitempty"`
	Line     *int    `json:"line,omitempty"`
	Session  *string `json:"session,omitempty"`
	Host     *string `json:"host,omitempty"`
}

// ListComments returns a record's comments, oldest first, line comments on its
// documents included. A document narrows them to that document's.
func (c *Client) ListComments(ctx context.Context, record, document string, limit *int) ([]Comment, error) {
	query := url.Values{"record": {record}}
	if document != "" {
		query.Set("document", document)
	}
	applyLimit(query, limit)
	var comments []Comment
	if err := c.Get(ctx, withQuery("/comments", query), &comments); err != nil {
		return nil, err
	}
	return comments, nil
}

// AddComment comments on a record or on one line of its document.
func (c *Client) AddComment(ctx context.Context, in CommentAddInput) (CommentWritten, error) {
	var written CommentWritten
	if err := c.Send(ctx, http.MethodPost, "/comments", in, &written); err != nil {
		return CommentWritten{}, err
	}
	return written, nil
}

// DeleteComment deletes one comment by its id.
func (c *Client) DeleteComment(ctx context.Context, id int) (CommentDeleted, error) {
	var deleted CommentDeleted
	if err := c.Send(ctx, http.MethodDelete, "/comments/"+strconv.Itoa(id), nil, &deleted); err != nil {
		return CommentDeleted{}, err
	}
	return deleted, nil
}
