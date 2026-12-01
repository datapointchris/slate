package cli

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

// upkeepStandIn answers each upkeep route with what the API answered a real
// pass, recorded under testdata/upkeep, and keeps each request's pass header.
type upkeepStandIn struct {
	t      *testing.T
	mu     sync.Mutex
	passes []string
}

func (s *upkeepStandIn) recorded(name string) []byte {
	body, err := os.ReadFile(filepath.Join("testdata", "upkeep", name+".json"))
	if err != nil {
		s.t.Fatal(err)
	}
	return body
}

func (s *upkeepStandIn) serve(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	s.passes = append(s.passes, r.Header.Get(upkeepPassHeader))
	s.mu.Unlock()
	w.Header().Set("Content-Type", "application/json")
	path := r.URL.Path
	switch {
	case strings.HasSuffix(path, "/upkeep/pending"):
		_, _ = w.Write(s.recorded("pending"))
	case strings.HasSuffix(path, "/upkeep/passes") && r.Method == http.MethodPost:
		_, _ = w.Write([]byte(`{"brief":` + string(s.recorded("brief")) + `,"side_effects":[],"warnings":[]}`))
	case strings.HasSuffix(path, "/upkeep/passes"):
		_, _ = w.Write(s.recorded("passes"))
	case strings.HasSuffix(path, "/finish"):
		_, _ = w.Write(s.recorded("finish"))
	default:
		http.NotFound(w, r)
	}
}

func standInUpkeep(t *testing.T) *upkeepStandIn {
	t.Helper()
	standIn := &upkeepStandIn{t: t}
	server := httptest.NewServer(http.HandlerFunc(standIn.serve))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-access-token")
	return standIn
}

func TestUpkeep_EachJSONOutputMatchesItsSchema(t *testing.T) {
	standInUpkeep(t)
	for _, read := range []struct {
		args   []string
		schema string
	}{
		{[]string{"upkeep", "pending", "--json"}, "upkeep-pending.schema.json"},
		{[]string{"upkeep", "run", "--json"}, "upkeep-brief.schema.json"},
		{[]string{"upkeep", "list", "--json"}, "upkeep-passes.schema.json"},
	} {
		out, err := runService(t, read.args...)
		if err != nil {
			t.Fatalf("%v: %v", read.args, err)
		}
		validateAgainst(t, read.schema, out)
	}
}

func TestUpkeep_EveryRequestCarriesThePassItsEnvironmentNames(t *testing.T) {
	standIn := standInUpkeep(t)
	t.Setenv(upkeepPassEnv, "12")
	if _, err := runService(t, "upkeep", "pending"); err != nil {
		t.Fatal(err)
	}
	t.Setenv(upkeepPassEnv, "")
	if _, err := runService(t, "upkeep", "pending"); err != nil {
		t.Fatal(err)
	}
	if got := standIn.passes; len(got) != 2 || got[0] != "12" || got[1] != "" {
		t.Errorf("the API saw %s %q, want 12 and then none", upkeepPassHeader, got)
	}
}

func TestUpkeep_FinishPrintsWhatThePassDidAndHowToUndoIt(t *testing.T) {
	standInUpkeep(t)
	out, err := runService(t, "upkeep", "finish", "1")
	if err != nil {
		t.Fatal(err)
	}
	for _, line := range []string{
		"slate upkeep · pass 1 · finished · read 2 changes · wrote 1 · 1 owed",
		"edited  1 acceptance",
		"undo: slate upkeep undo 1",
	} {
		if !strings.Contains(out, line) {
			t.Errorf("finish should print %q:\n%s", line, out)
		}
	}
}
