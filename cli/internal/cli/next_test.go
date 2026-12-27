package cli

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/datapointchris/slate/cli/internal/api"
)

// `slate next --for 1544` is a coordinator reading its whole plan, so the default cap
// of ten rows would hide work it has to run.
func TestNextForAPlanShowsEveryRowAndWhatEachUnblocks(t *testing.T) {
	rows := make([]string, defaultNextLimit+2)
	for i := range rows {
		rows[i] = fmt.Sprintf(`{"kind": "issue", "number": %d, "title": "Stage %d", "step": "build", "unblocks": [2242], "placed_by": "waiter", "raised_by": 1544,
		  "record": {"number": %d, "title": "Stage %d", "status": "open"}}`, 3000+i, i, 3000+i, i)
	}
	rows[0] = strings.Replace(rows[0], `"unblocks"`, `"also_in_claimed_plans": [4587], "unblocks"`, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/queue" || r.URL.Query().Get("for_record") != "1544" {
			t.Errorf("asked %s, want the queue for 1544", r.URL)
		}
		answerAsAsked(w, r)
		_, _ = w.Write([]byte(`{"queue": [` + strings.Join(rows, ",") + `], "claimed": []}`))
	}))
	t.Cleanup(server.Close)
	asService(t, serviceIDP(t).URL, server.URL, serviceSecret)

	out, err := runService(t, "next", "--for", "#1544")
	if err != nil {
		t.Fatalf("slate next --for '#1544': %v", err)
	}
	if !strings.Contains(out, fmt.Sprintf("Stage %d", len(rows)-1)) || !strings.Contains(out, "unblocks #2242") ||
		!strings.Contains(out, "also in the claimed plan of #4587") {
		t.Errorf("the plan printed:\n%s", out)
	}

	out, err = runService(t, "next", "--for", "#1544", "--json")
	if err != nil {
		t.Fatalf("slate next --for '#1544' --json: %v", err)
	}
	var printed struct {
		Queue []struct {
			PlacedBy string `json:"placed_by"`
			RaisedBy int    `json:"raised_by"`
		} `json:"queue"`
	}
	if err := json.Unmarshal([]byte(out), &printed); err != nil || len(printed.Queue) == 0 || printed.Queue[0].PlacedBy != "waiter" || printed.Queue[0].RaisedBy != 1544 {
		t.Errorf("--json should name what placed each row and what raised it, printed:\n%s", out)
	}
}

func TestQueueRowNotes_AnInitiativeNamesEachOpenRecordItWaitsOnBeforeItsOpenIssues(t *testing.T) {
	waits := func(entries ...api.RecordSummary) api.QueueRow {
		return api.QueueRow{Initiative: &api.Initiative{OpenCount: 1, DependsOn: entries}}
	}
	entry := func(kind string, number int, status string) api.RecordSummary {
		return api.RecordSummary{Kind: kind, Number: number, Status: &status}
	}
	for name, c := range map[string]struct {
		row  api.QueueRow
		want []string
	}{
		"open waits": {
			waits(entry("initiative", 4769, "active"), entry("issue", 12, "open"), entry("initiative", 1835, "completed")),
			[]string{"waits on #4769, #12", "1 open issue"},
		},
		"every wait closed": {
			waits(entry("initiative", 1835, "completed"), entry("initiative", 7, "dropped"), entry("issue", 12, "canceled")),
			[]string{"1 open issue"},
		},
	} {
		if got := queueRowNotes(c.row, time.Now()); !slices.Equal(got, c.want) {
			t.Errorf("%s: notes %q, want %q", name, got, c.want)
		}
	}
}
