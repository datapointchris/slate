package api

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strconv"
	"strings"
	"testing"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// pagingAPI pages numbers two at a time, at most limit, as the API pages a list. Its first answer
// to a request carrying the token moved is 410 page_moved. It records each request's query.
func pagingAPI(t *testing.T, numbers []int, moved string) (*Client, *[]string) {
	t.Helper()
	var asked []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asked = append(asked, r.URL.RawQuery)
		query := r.URL.Query()
		token := query.Get("page_token")
		if token != "" && token == moved {
			moved = ""
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusGone)
			_, _ = w.Write([]byte(`{"error": "Gone", "message": "the rows before this page moved", "code": "page_moved"}`))
			return
		}
		start, _ := strconv.Atoi(token)
		limit, _ := strconv.Atoi(query.Get("limit"))
		end := min(len(numbers), start+min(2, limit))
		w.Header().Set("X-Total-Count", strconv.Itoa(len(numbers)))
		if end < len(numbers) {
			query.Set("page_token", strconv.Itoa(end))
			w.Header().Set("Link", fmt.Sprintf(`<%s?%s>; rel="next"`, r.URL.Path, query.Encode()))
		}
		rows := make([]string, 0, end-start)
		for _, number := range numbers[start:end] {
			rows = append(rows, fmt.Sprintf(`{"number": %d, "name": "%d"}`, number, number))
		}
		body := "[" + strings.Join(rows, ",") + "]"
		if strings.HasPrefix(r.Header.Get("Accept"), transport.ResourceMediaType) {
			w.Header().Set("Content-Type", transport.ResourceMediaType)
			body = `{"feed_cursor": "1.2.3", "items": ` + body + `}`
		} else {
			w.Header().Set("Content-Type", "application/json")
		}
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(srv.Close)
	return New(srv.URL, staticTokenClient("t")), &asked
}

// fleet's --json reads join every page into one resource list, and a page whose earlier rows
// moved sends the read back to the first page rather than joining rows from two orders.
func TestReadPages_JoinsEveryResourcePageAndReadsAgainWhereThePrefixMoved(t *testing.T) {
	client, asked := pagingAPI(t, []int{1, 2, 3, 4, 5}, "2")
	ctx, answer := transport.AskForResource(context.Background())
	if _, err := client.ListIssues(ctx, IssueFilter{}, Window{}, "", nil); err != nil {
		t.Fatalf("ListIssues: %v", err)
	}
	var joined struct {
		FeedCursor string `json:"feed_cursor"`
		Items      []struct {
			Name string `json:"name"`
		} `json:"items"`
	}
	if err := json.Unmarshal(answer.Body, &joined); err != nil {
		t.Fatalf("decode the joined answer %s: %v", answer.Body, err)
	}
	names := make([]string, len(joined.Items))
	for i, item := range joined.Items {
		names[i] = item.Name
	}
	if !slices.Equal(names, []string{"1", "2", "3", "4", "5"}) || joined.FeedCursor != "1.2.3" || len(*asked) != 5 {
		t.Errorf("joined %v with feed_cursor %q in %d requests %v, want 1 to 5 and 1.2.3 in 5: two, a 410, then three",
			names, joined.FeedCursor, len(*asked), *asked)
	}
}

// A --limit stops the walk at its count, asking each page for no more than is left, and says
// whether the API holds more past it.
func TestReadPages_StopsAtTheLimitAndSaysWhetherMoreRemain(t *testing.T) {
	client, asked := pagingAPI(t, []int{1, 2, 3, 4, 5}, "")
	limit := 3
	listed, err := client.ListWorklogsSayingWhetherMoreRemain(context.Background(), WorklogFilter{}, &limit)
	if err != nil {
		t.Fatalf("ListWorklogsSayingWhetherMoreRemain: %v", err)
	}
	wantAsked := []string{"limit=3", "limit=1&page_token=2"}
	if len(listed.Worklogs) != 3 || !listed.More || listed.Total == nil || *listed.Total != 5 || !slices.Equal(*asked, wantAsked) {
		t.Errorf("read %d worklogs, more %v, total %v, asking %v; want 3, more, 5, asking %v",
			len(listed.Worklogs), listed.More, listed.Total, *asked, wantAsked)
	}
}

// An API older than paging sends no count and no next link. A read that fills its limit then
// says more may remain, so the worklogs tab still offers to read further. A short read says none.
func TestReadPages_AnAPIOlderThanPagingSaysMoreRemainWhenTheLimitFills(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		limit, err := strconv.Atoi(r.URL.Query().Get("limit"))
		if err != nil {
			limit = 5
		}
		rows := make([]string, min(5, limit))
		for i := range rows {
			rows[i] = fmt.Sprintf(`{"name": "%d"}`, i+1)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte("[" + strings.Join(rows, ",") + "]"))
	}))
	t.Cleanup(srv.Close)
	client := New(srv.URL, staticTokenClient("t"))
	for _, tc := range []struct {
		limit *int
		rows  int
		more  bool
	}{{limit: new(3), rows: 3, more: true}, {rows: 5}} {
		listed, err := client.ListWorklogsSayingWhetherMoreRemain(context.Background(), WorklogFilter{}, tc.limit)
		if err != nil {
			t.Fatalf("ListWorklogsSayingWhetherMoreRemain: %v", err)
		}
		if len(listed.Worklogs) != tc.rows || listed.More != tc.more {
			t.Errorf("limit %v read %d worklogs, more %v; want %d, more %v", tc.limit, len(listed.Worklogs), listed.More, tc.rows, tc.more)
		}
	}
}
