package cli

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// standInForecasts answers the forecast and step routes with what the API
// answered a seeded slate, recorded under testdata/forecasts.
func standInForecasts(t *testing.T) {
	t.Helper()
	recorded := func(name string) []byte {
		body, err := os.ReadFile(filepath.Join("testdata", "forecasts", name+".json"))
		if err != nil {
			t.Fatal(err)
		}
		return body
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		path := r.URL.Path
		switch {
		case strings.HasSuffix(path, "/forecasts") && r.URL.Query().Get("by") == "pursuit":
			_, _ = w.Write(recorded("forecast-by-pursuit"))
		case strings.HasSuffix(path, "/forecasts"):
			_, _ = w.Write(recorded("forecast-by-initiative"))
		case strings.HasSuffix(path, "/steps/design/outcome") && r.Method == http.MethodPut:
			_, _ = w.Write(recorded("step-outcome-written"))
		case strings.HasPrefix(path, "/api/v1/initiatives/") && strings.HasSuffix(path, "/steps"):
			_, _ = w.Write(recorded("initiative-steps"))
		case strings.HasPrefix(path, "/api/v1/issues/") && strings.HasSuffix(path, "/steps"):
			_, _ = w.Write(recorded("issue-steps"))
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-access-token")
}

func TestForecast_EachJSONOutputMatchesItsSchema(t *testing.T) {
	standInForecasts(t)
	for _, read := range []struct {
		args   []string
		schema string
	}{
		{[]string{"forecast", "--by", "initiative", "--json"}, "forecast.schema.json"},
		{[]string{"forecast", "--by", "pursuit", "--json"}, "forecast.schema.json"},
		{[]string{"initiatives", "steps", "3", "--json"}, "initiative-steps.schema.json"},
		{[]string{"issues", "steps", "4", "--json"}, "issue-steps.schema.json"},
	} {
		out, err := runService(t, read.args...)
		if err != nil {
			t.Fatalf("%v: %v", read.args, err)
		}
		validateAgainst(t, read.schema, out)
	}
}

func TestForecast_TheTextSaysWhichLaneNeverFinishesAndThatTheRuleDecides(t *testing.T) {
	standInForecasts(t)
	for _, read := range []struct {
		args  []string
		wants []string
	}{
		{[]string{"forecast", "--by", "initiative"}, []string{
			"no finish while arrivals outrun closes: 30 arriving a week, 20 closed",
			"4 slots, 40 left",
			"1  #1    2026-12-08  2026-12-08",
		}},
		{[]string{"initiatives", "steps", "3"}, []string{
			"It decides, and history's recommendation changes nothing.",
			"too little history: 2 design outcomes like it, so the rule decides",
			"no catch recorded: the rule decides",
		}},
		{[]string{"issues", "steps", "4"}, []string{"depth:      one shot, from its documents: none"}},
	} {
		out, err := runService(t, read.args...)
		if err != nil {
			t.Fatalf("%v: %v", read.args, err)
		}
		for _, want := range read.wants {
			if !strings.Contains(out, want) {
				t.Errorf("%v printed\n%s\nwithout %q", read.args, out, want)
			}
		}
	}
}
