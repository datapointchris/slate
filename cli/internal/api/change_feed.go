package api

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// FeedCursorHeader names the header in which a read of a followable collection or resource
// answers where the change feed stood before it, and the change feed answers its next cursor.
const FeedCursorHeader = "Slate-Feed-Cursor"

// FeedEvent is one CloudEvent the change feed answered: as the API wrote it, and decoded.
type FeedEvent struct {
	Raw json.RawMessage
	ResourceChangedEvent
}

// FeedPage is the events after a cursor, and the cursor the read moved to, which is past every
// row it read whether or not the row was an event.
type FeedPage struct {
	Events []FeedEvent
	Next   string
}

// ReadFeedEvents reads the change feed after cursor as CloudEvents, each the write of one row to
// one record or worklog.
func (c *Client) ReadFeedEvents(ctx context.Context, cursor string, limit *int) (FeedPage, error) {
	query := url.Values{"after": {cursor}}
	applyLimit(query, limit)
	ctx, answer := transport.AskForMediaType(ctx, transport.CloudEventsBatchMediaType)
	ctx, header := transport.KeepAnsweredHeader(ctx)
	if err := c.Get(ctx, withQuery("/changes", query), nil); err != nil {
		return FeedPage{}, err
	}
	var raws []json.RawMessage
	if err := json.Unmarshal(answer.Body, &raws); err != nil {
		return FeedPage{}, fmt.Errorf("decode the change feed's CloudEvents: %w", err)
	}
	page := FeedPage{Events: make([]FeedEvent, 0, len(raws)), Next: header.Get(FeedCursorHeader)}
	for _, raw := range raws {
		event := FeedEvent{Raw: raw}
		if err := json.Unmarshal(raw, &event.ResourceChangedEvent); err != nil {
			return FeedPage{}, fmt.Errorf("decode a change feed event: %w", err)
		}
		page.Events = append(page.Events, event)
	}
	if page.Next == "" {
		return FeedPage{}, fmt.Errorf("the change feed answered no %s header, so it predates following", FeedCursorHeader)
	}
	return page, nil
}

// ExportChanges sends the log collector each slate.resource_changed record that ids names again,
// and answers which it sent and which name no event of the feed's current epoch.
func (c *Client) ExportChanges(ctx context.Context, ids []string) (ChangesExported, error) {
	var exported ChangesExported
	if err := c.Send(ctx, http.MethodPost, "/changes/export", map[string][]string{"ids": ids}, &exported); err != nil {
		return ChangesExported{}, err
	}
	return exported, nil
}
