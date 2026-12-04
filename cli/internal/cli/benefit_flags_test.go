package cli

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

// The upkeep agent judges a benefit through an edit and reads the record from
// its --json, so an edit that only judges answers as one that writes fields:
// the record as its resource under resource, and the benefit beside it.
func TestEdit_JudgingAloneAnswersWithTheRecordAndTheBenefit(t *testing.T) {
	for _, kind := range []string{"issue", "initiative", "idea"} {
		t.Run(kind, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				answerAsAsked(w, r)
				if r.Method == http.MethodGet {
					_, _ = w.Write([]byte(`{"schema_version":1,"name":"slate/records/412","metadata":{"identifiers":{"slate-record":412}}}`))
					return
				}
				if r.Method != http.MethodPut || r.URL.Path != "/api/v1/records/412/benefit" {
					t.Errorf("sent %s %s, want a read and then PUT /api/v1/records/412/benefit", r.Method, r.URL.Path)
				}
				_, _ = w.Write([]byte(`{"number":412,"benefit_per_week":2,"benefit_reason":"r","benefit_unit":"units","side_effects":[],"warnings":[]}`))
			}))
			t.Cleanup(server.Close)
			handToken(t, server.URL, "handed-access-token")

			out, err := runTreeOut(t, kind+"s", "edit", "412", "--benefit-per-week=2", "--benefit-reason=r", "--json")
			if err != nil {
				t.Fatal(err)
			}
			var printed map[string]json.RawMessage
			if err := json.Unmarshal([]byte(out), &printed); err != nil {
				t.Fatalf("decode %s: %v", out, err)
			}
			var resource struct {
				Name string `json:"name"`
			}
			if err := json.Unmarshal(printed["resource"], &resource); err != nil || resource.Name != "slate/records/412" {
				t.Errorf("printed %s, want slate/records/412 under resource", out)
			}
			var benefit struct {
				Number int `json:"number"`
			}
			if err := json.Unmarshal(printed["benefit"], &benefit); err != nil || benefit.Number != 412 {
				t.Errorf("printed %s, want #412 under benefit", out)
			}
		})
	}
}
