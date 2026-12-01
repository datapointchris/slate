package cli

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"
	"github.com/datapointchris/tuidrive"

	"github.com/datapointchris/slate/cli/internal/api"
)

// The child process the terminal test starts runs the tabs on the stand-in these name.
const (
	planViewsOnThisTerminal = "SLATE_PLAN_VIEWS_ON_THIS_TERMINAL"
	planViewsAPI            = "SLATE_PLAN_VIEWS_API"
	planViewsView           = "SLATE_PLAN_VIEWS_VIEW"
)

// servePlanViews stands in for slate's API under the plans, rounds and forecast tabs. The
// default cut is 101, claimed, then 102 and 103. 101 shares three paths with 102 and
// two with 103. 101's plan runs in three rounds, its last issue held. The forecast is the one
// testdata/forecasts records, where the free lane's arrivals outrun its closes. Slot 1's score
// rose over three days.
func servePlanViews(t *testing.T) http.HandlerFunc {
	forecast, err := os.ReadFile(filepath.Join("testdata", "forecasts", "forecast-by-initiative.json"))
	if err != nil {
		t.Fatal(err)
	}
	repo := func(name string) *string { return &name }
	issueRow := func(number, round int, title, repoName string, initiative int, unblocks []int, holder *string) api.QueueRow {
		row := api.QueueRow{Kind: api.RecordKindIssue, Number: number, Title: title, Step: "build", Unblocks: unblocks, Round: &round, Holder: holder}
		row.Record = map[string]any{
			"number": number, "title": title, "repo": repoName, "status": "open", "paths": []string{"cmd/" + repoName},
			"description": "Change " + title + ".", "initiative": map[string]any{"number": initiative, "name": "plan", "status": "active", "priority": 2},
		}
		return row
	}
	return func(w http.ResponseWriter, r *http.Request) {
		var answer any
		switch r.URL.Path {
		case "/api/v1/initiatives/shared-paths":
			next := 10
			answer = api.SharedPaths{
				NextInOrder: &next,
				Plans: []api.SharedPathsPlan{
					{Number: 101, Name: "One turn-end vocabulary defines every closing word", Holder: repo("agent-a"), IssuesNamingPaths: 7, Paths: 12},
					{Number: 102, Name: "Every rule states why it holds", IssuesNamingPaths: 3, Paths: 4},
					{Number: 103, Name: "Every value list one repo copies from another", IssuesNamingPaths: 2, Paths: 2},
				},
				Pairs: []api.SharedPathsPair{
					{Initiatives: [2]int{101, 102}, Paths: []string{"agents:instructions", "agents:output-styles/plain.md", "agents:profiles/baseline.toml"}},
					{Initiatives: [2]int{101, 103}, Paths: []string{"catalog:contracts", "tracker:cmd/vocab.go"}},
				},
			}
		case "/api/v1/queue":
			queue := api.Queue{Queue: []api.QueueRow{}, Claimed: []api.QueueRow{}}
			switch r.URL.Query().Get("for_record") {
			case "101":
				queue.Queue = []api.QueueRow{
					issueRow(111, 1, "One turn-end vocabulary file defines every closing word", "agents", 101, []int{112}, nil),
					issueRow(112, 2, "Three silver views read each turn's end", "warehouse", 101, []int{113}, nil),
				}
				queue.Claimed = []api.QueueRow{issueRow(113, 3, "tracker reads decision_name from the warehouse", "tracker", 102, nil, repo("agent-b"))}
			case "102":
				queue.Queue = []api.QueueRow{issueRow(121, 1, "The library's output-style standard", "library", 102, nil, nil)}
			}
			raw, err := json.Marshal(queue)
			if err != nil {
				t.Error(err)
			}
			answer = json.RawMessage(raw)
		case "/api/v1/forecasts":
			answer = json.RawMessage(forecast)
		case "/api/v1/records/placed-scores":
			low, mid, high := 0.1, 0.5, 0.9
			answer = api.PlacedScoreDays{
				Zone: "UTC", Days: []string{"2026-11-29", "2026-11-30", "2026-12-01"},
				Records: []api.RecordPlacedScores{{Number: 1, Scores: []*float64{&low, &mid, &high}}},
			}
		case "/api/v1/pursuits":
			answer = []api.Pursuit{}
		default:
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(answer)
	}
}

// Each tab prints the snapshot its schema describes, and --once draws the sketch it is built on.
func TestThePlanViewsPrintTheirSnapshotsAndFrames(t *testing.T) {
	server := httptest.NewServer(servePlanViews(t))
	t.Cleanup(server.Close)
	asService(t, serviceIDP(t).URL, server.URL, serviceSecret)
	for _, view := range []struct{ name, schema, drawn string }{
		{tabPlans, "tui-plans.schema.json", "One turn-end vocabulary defines every closing word"},
		{tabRounds, "tui-rounds.schema.json", "round 3 · 1 issue"},
		{tabForecast, "tui-forecast.schema.json", "no finish while arrivals outrun closes"},
	} {
		out, err := runService(t, "tui", "--view", view.name, "--json")
		if err != nil {
			t.Fatalf("%s --json: %v", view.name, err)
		}
		validateAgainst(t, view.schema, out)
		frame, err := runService(t, "tui", "--view", view.name, "--once")
		if err != nil {
			t.Fatalf("%s --once: %v", view.name, err)
		}
		if !strings.Contains(frame, view.drawn) {
			t.Errorf("%s --once should draw %q:\n%s", view.name, view.drawn, frame)
		}
	}
}

// The tabs run under Bubble Tea on a pty, so the keys reach them through the input reader and
// every read lands off the loop, as a person meets them.
func TestThePlanViewsDrawOnARealTerminal(t *testing.T) {
	if os.Getenv(planViewsOnThisTerminal) == "1" {
		client := api.New(os.Getenv(planViewsAPI), http.DefaultClient)
		writer := newRankAndPinWriter(client)
		in := tabInputs{client: client, writer: writer, initiatives: func() *initiativesBoard {
			return newInitiativesBoard(client, writer, "", boardScope{kind: scopePerBand, perBand: defaultBoardPerBand}, "")
		}}
		tabs, err := openTabs(tuiTabList(in), os.Getenv(planViewsView))
		if err != nil {
			t.Fatal(err)
		}
		if _, err := tea.NewProgram(tabs).Run(); err != nil {
			t.Fatal(err)
		}
		return
	}
	server := httptest.NewServer(servePlanViews(t))
	t.Cleanup(server.Close)
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	open := func(t *testing.T, view string) *tuidrive.Terminal {
		return tuidrive.Start(t, tuidrive.Program{
			Path: self, Args: []string{"-test.run=^TestThePlanViewsDrawOnARealTerminal$"}, Cols: 150, Rows: 40,
			Env: map[string]string{planViewsOnThisTerminal: "1", planViewsAPI: server.URL, planViewsView: view},
		})
	}
	quit := func(t *testing.T, term *tuidrive.Terminal) {
		term.Press("q")
		if code := term.WaitExit(); code != 0 {
			t.Fatalf("the tab exited %d after q", code)
		}
	}

	t.Run("plans", func(t *testing.T) {
		term := open(t, tabPlans)
		term.WaitForPattern(`PLAN\s+101\s+102\s+103`)
		term.WaitFor("claimed · 1")
		term.WaitForPattern(`101\s+One turn-end vocabulary defines every \S+\s+·\s+3\s+2\s`)
		term.Press("?")
		term.WaitFor("move the column to the plan after, whose cell enter opens")
		term.Press("esc")
		term.WaitGone("move the column to the plan after, whose cell enter opens")
		term.WaitForPattern(`102\s+Every rule states why it holds\s+3\s+·\s`)
		term.Press("l")
		term.WaitFor("column 102 Every rule states why it holds")
		term.Press("enter")
		term.WaitFor("101 × 102 · 3 shared paths")
		term.WaitFor("agents:output-styles/plain.md")
		term.WaitFor("tracker:cmd/vocab.go")
		term.Press("space")
		term.WaitGone("101 × 102 · 3 shared paths")
		term.Press("r")
		term.WaitFor("round 3 · 1 issue")
		quit(t, term)
	})

	t.Run("rounds", func(t *testing.T) {
		term := open(t, tabRounds)
		term.WaitFor("plan 101 One turn-end vocabulary defines every closing word")
		term.Press("?")
		term.WaitFor("read the plan after in the default cut of the plans tab")
		term.Press("esc")
		term.WaitGone("read the plan after in the default cut of the plans tab")
		term.WaitForPattern(`112\s+warehouse\s+#111\s+Three silver views read each turn's end`)
		term.WaitForPattern(`113\s+tracker\s+#112\s+tracker reads decision_name from the warehouse\s+held by agent-b`)
		term.Press("enter")
		term.WaitFor("Change One turn-end vocabulary file defines every closing word.")
		term.Press("space")
		term.Press("l")
		term.WaitFor("plan 102 Every rule states why it holds")
		term.WaitFor("The library's output-style standard")
		quit(t, term)
	})

	t.Run("forecast", func(t *testing.T) {
		term := open(t, tabForecast)
		term.WaitFor("initiative lane · 1 slot")
		term.WaitForPattern(`1\s+1\s+.*2026-12-08.*▁▅█`)
		term.WaitFor("no finish while arrivals outrun closes")
		term.WaitForPattern(`19\s+.*no finish\s+no finish`)
		term.Press("j")
		term.Press("enter")
		term.WaitFor("its lane's arrivals outrun its closes, so the work ahead never runs out")
		quit(t, term)
	})
}
