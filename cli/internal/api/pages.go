package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net/http"
	"net/url"
	"regexp"
	"strconv"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// PageRows is the most rows that one request asks for. It copies the API's PAGE_ROWS_MAX, and
// TestVocabularies_EachCopyHoldsWhatTheAPITakes holds the two together.
const PageRows = 500

const (
	totalCountHeader = "X-Total-Count"
	pageMovedCode    = "page_moved"
	pageWalks        = 3
)

// Listed says how much of a list one read holds. Total counts every row that matches, and is nil
// where the API sent no count, as one older than paging does. More says rows remain past the read.
type Listed struct {
	Total *int
	More  bool
}

var nextLink = regexp.MustCompile(`<([^>]*)>\s*;\s*rel="?next"?`)

// readPages reads the list at path a page at a time, following each answer's Link rel="next", until
// want rows came or no page is left. A nil want reads every row.
//
// The pages join into out, or into the resource answer that ctx asks for. paged names the list
// that a page cuts in an answer that is an object: items in a resource list, queue in the queue.
// A walk that meets 410 page_moved reads again from the first page, as the API asks.
func (c *Client) readPages(ctx context.Context, path string, query url.Values, want *int, paged string, out any) (Listed, error) {
	var err error
	for range pageWalks {
		var listed Listed
		if listed, err = c.walkPages(ctx, path, query, want, paged, out); !pageMoved(err) {
			return listed, err
		}
	}
	return Listed{}, fmt.Errorf("the rows of %s moved during each of %d reads of its pages: %w", path, pageWalks, err)
}

func (c *Client) walkPages(ctx context.Context, path string, query url.Values, want *int, paged string, out any) (Listed, error) {
	resource, asksForResource := transport.AnswerAskedFor(ctx)
	var pages []json.RawMessage
	var listed Listed
	rows := 0
	asked := maps.Clone(query)
	for {
		limit := PageRows
		if want != nil {
			limit = min(PageRows, *want-rows)
		}
		asked.Set("limit", strconv.Itoa(limit))
		body, header, err := c.page(ctx, withQuery(path, asked), resource, asksForResource)
		if err != nil {
			return Listed{}, err
		}
		count, err := pageRows(body, paged)
		if err != nil {
			return Listed{}, fmt.Errorf("read a page of %s: %w", path, err)
		}
		rows += count
		pages = append(pages, body)
		listed.Total, err = totalCount(header)
		if err != nil {
			return Listed{}, err
		}
		fullWithNoCount := listed.Total == nil && count == limit
		if fullWithNoCount && (want == nil || rows < *want) {
			return c.readWhole(ctx, path, query, want, paged, resource, asksForResource, out)
		}
		next, err := nextQuery(header)
		if err != nil {
			return Listed{}, err
		}
		listed.More = next != nil || fullWithNoCount
		if next == nil || (want != nil && rows >= *want) {
			break
		}
		asked = next
	}
	joined, err := joinPages(pages, paged)
	if err != nil {
		return Listed{}, fmt.Errorf("join the pages of %s: %w", path, err)
	}
	return listed, keepAnswer(joined, resource, asksForResource, out)
}

// readWhole reads the list once with the caller's own limit, as an API older than paging answers it.
// Such an API sends no count, so a read that fills the limit says more may remain.
func (c *Client) readWhole(
	ctx context.Context, path string, query url.Values, want *int, paged string, resource *transport.ResourceAnswer, asksForResource bool, out any,
) (Listed, error) {
	whole := maps.Clone(query)
	applyLimit(whole, want)
	body, _, err := c.page(ctx, withQuery(path, whole), resource, asksForResource)
	if err != nil {
		return Listed{}, err
	}
	rows, err := pageRows(body, paged)
	if err != nil {
		return Listed{}, fmt.Errorf("read the list of %s: %w", path, err)
	}
	return Listed{More: want != nil && rows >= *want}, keepAnswer(body, resource, asksForResource, out)
}

func (c *Client) page(ctx context.Context, path string, resource *transport.ResourceAnswer, asksForResource bool) (json.RawMessage, http.Header, error) {
	var body json.RawMessage
	header, err := c.GetWithHeader(ctx, path, &body)
	if err != nil {
		return nil, nil, err
	}
	if asksForResource {
		body = resource.Body
	}
	return body, header, nil
}

func keepAnswer(body json.RawMessage, resource *transport.ResourceAnswer, asksForResource bool, out any) error {
	if asksForResource {
		resource.Body = body
		return nil
	}
	if err := json.Unmarshal(body, out); err != nil {
		return fmt.Errorf("decode API response: %w", err)
	}
	return nil
}

func pageMoved(err error) bool {
	var apiErr *transport.APIError
	return errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusGone && apiErr.Code == pageMovedCode
}

func totalCount(header http.Header) (*int, error) {
	raw := header.Get(totalCountHeader)
	if raw == "" {
		return nil, nil
	}
	total, err := strconv.Atoi(raw)
	if err != nil {
		return nil, fmt.Errorf("read the API's %s %q: %w", totalCountHeader, raw, err)
	}
	return &total, nil
}

// nextQuery is the query of the answer's Link rel="next", and nil on the last page. The client
// keeps its own path and base, so only the query is read from the link.
func nextQuery(header http.Header) (url.Values, error) {
	match := nextLink.FindStringSubmatch(header.Get("Link"))
	if match == nil {
		return nil, nil
	}
	next, err := url.Parse(match[1])
	if err != nil {
		return nil, fmt.Errorf("read the API's Link %q: %w", match[1], err)
	}
	return next.Query(), nil
}

// pageRows counts how many rows a page holds: the whole of a list answer, or its paged field.
func pageRows(body json.RawMessage, paged string) (int, error) {
	rows, _, err := pagedList(body, paged)
	return len(rows), err
}

// joinPages is one answer holding every page's rows in turn, with each other field from the first page.
func joinPages(pages []json.RawMessage, paged string) (json.RawMessage, error) {
	if len(pages) == 1 {
		return pages[0], nil
	}
	var rows []json.RawMessage
	for _, page := range pages {
		listed, _, err := pagedList(page, paged)
		if err != nil {
			return nil, err
		}
		rows = append(rows, listed...)
	}
	if rows == nil {
		rows = []json.RawMessage{}
	}
	_, fields, err := pagedList(pages[0], paged)
	if err != nil {
		return nil, err
	}
	if fields == nil {
		return json.Marshal(rows)
	}
	if fields[paged], err = json.Marshal(rows); err != nil {
		return nil, err
	}
	return json.Marshal(fields)
}

// pagedList is the rows of a page, and the page's fields where it is an object rather than a list.
func pagedList(body json.RawMessage, paged string) ([]json.RawMessage, map[string]json.RawMessage, error) {
	if trimmed := bytes.TrimSpace(body); len(trimmed) > 0 && trimmed[0] == '[' {
		var rows []json.RawMessage
		err := json.Unmarshal(trimmed, &rows)
		return rows, nil, err
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(body, &fields); err != nil {
		return nil, nil, err
	}
	var rows []json.RawMessage
	if raw, ok := fields[paged]; ok {
		if err := json.Unmarshal(raw, &rows); err != nil {
			return nil, nil, fmt.Errorf("%s: %w", paged, err)
		}
	}
	return rows, fields, nil
}
