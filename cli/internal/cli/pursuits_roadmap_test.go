package cli

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

// The answer is what the API gave `GET /pursuits/1/roadmap` after a roadmap set on a seeded slate.
func TestPursuitsRoadmapShow_JSONMatchesItsSchema(t *testing.T) {
	body, err := os.ReadFile(filepath.Join("testdata", "recorded", "pursuit-roadmap.json"))
	if err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/pursuits/1/roadmap" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write(body)
	}))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-access-token")

	out, err := runService(t, "pursuits", "roadmap", "show", "1", "--json")
	if err != nil {
		t.Fatal(err)
	}
	validateAgainst(t, "pursuit-roadmap.schema.json", out)
}

// A producer that printed nothing into `roadmap set --file -` must not clear the roadmap.
func TestReadRoadmapFile_RefusesAFileWithNoPhasesKeyAndClearsOnlyOnAnEmptyList(t *testing.T) {
	for _, body := range []string{"", "# nothing yet\n", "{}\n", "phases:\n"} {
		if phases, err := readRoadmapFile(body); err == nil {
			t.Errorf("readRoadmapFile(%q) = %v, want an error naming the missing phases key", body, phases)
		}
	}
	phases, err := readRoadmapFile("phases: []\n")
	if err != nil || phases == nil || len(phases) != 0 {
		t.Errorf("readRoadmapFile(\"phases: []\") = %#v, %v, want an empty list that clears the roadmap", phases, err)
	}
}
