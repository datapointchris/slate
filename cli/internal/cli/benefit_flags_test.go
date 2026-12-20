package cli

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// The upkeep agent judges a benefit through an edit, so an edit that only
// judges prints the judgment's own resource answer, which the API reads after
// the judgment. The read before it only resolves the record's number.
func TestEdit_JudgingAlonePrintsTheJudgmentsResourceAnswer(t *testing.T) {
	const judged = `{"side_effects":[],"warnings":[],"resource":{"schema_version":1,"name":"slate/records/412","status":{"benefit_per_week":2}}}`
	for _, kind := range []string{"issue", "initiative", "idea"} {
		t.Run(kind, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				answerAsAsked(w, r)
				asked := strings.HasPrefix(r.Header.Get("Accept"), transport.ResourceMediaType)
				switch {
				case r.Method == http.MethodGet && !asked:
					_, _ = w.Write([]byte(`{"number":412}`))
				case r.Method == http.MethodPut && r.URL.Path == "/api/v1/records/412/benefit" && asked:
					_, _ = w.Write([]byte(judged))
				default:
					t.Errorf("sent %s %s asking for the resource %t; want a plain read, then PUT /api/v1/records/412/benefit asking for it", r.Method, r.URL.Path, asked)
				}
			}))
			t.Cleanup(server.Close)
			handToken(t, server.URL, "handed-access-token")

			out, err := runTreeOut(t, kind+"s", "edit", "412", "--benefit-per-week=2", "--benefit-reason=r", "--json")
			if err != nil {
				t.Fatal(err)
			}
			var printed bytes.Buffer
			if err := json.Compact(&printed, []byte(out)); err != nil || printed.String() != judged {
				t.Errorf("printed %s, want the judgment's answer %s", out, judged)
			}
		})
	}
}
