package cli

import (
	"encoding/json"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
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

// When the API adds a reason for a missing date, the generated forecast schema lists it. Without
// its words here, every date cell and slot read would print the API's raw key.
func TestForecast_EveryUndatedReasonTheSchemaListsHasItsWords(t *testing.T) {
	text, err := os.ReadFile("forecast.schema.json")
	if err != nil {
		t.Fatal(err)
	}
	var schema any
	if err := json.Unmarshal(text, &schema); err != nil {
		t.Fatal(err)
	}
	listed := map[string]bool{}
	var walk func(node any)
	walk = func(node any) {
		switch node := node.(type) {
		case map[string]any:
			if node["title"] == "Undated" {
				options, _ := node["anyOf"].([]any)
				for _, option := range options {
					enum, _ := option.(map[string]any)["enum"].([]any)
					for _, reason := range enum {
						listed[reason.(string)] = true
					}
				}
			}
			for _, child := range node {
				walk(child)
			}
		case []any:
			for _, child := range node {
				walk(child)
			}
		}
	}
	walk(schema)
	if schemaKeys, ours := slices.Sorted(maps.Keys(listed)), slices.Sorted(maps.Keys(undatedReasons)); !slices.Equal(schemaKeys, ours) {
		t.Errorf("forecast.schema.json lists undated reasons %v, and undatedReasons words %v", schemaKeys, ours)
	}
}
