package cli

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// The stub answers one cut resource whatever is asked, so this pins what the CLI sends and prints.
// The API's suite pins the cut itself.
func TestFields_TextPrintsEachSelectedPartOrOnePathsBareValue(t *testing.T) {
	const resource = `{"schema_version":1,"kind":"issue","name":"slate/records/412",
		"metadata":{"owners":["slate/records/400"],"identifiers":{"slate-record":412}},
		"spec":{"title":"Rename the flag","description":null},
		"status":{"state":"open","conditions":[{"type":"Ready","status":"True","reason":"NothingBlocks"}],"claim":null}}`
	var asked []string
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fields := r.URL.Query().Get("fields")
		asked = append(asked, r.URL.Path+" "+fields)
		switch {
		case strings.Contains(fields, "nonesuch"):
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusUnprocessableEntity)
			_, _ = w.Write([]byte(`{"error":"Unprocessable Content","message":"'spec.nonesuch' names no field this route answers","code":"unknown_field","field":"spec.nonesuch"}`))
		case strings.HasSuffix(r.URL.Path, "/totals"):
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"worklog_count":3}`))
		default:
			answerAsAsked(w, r)
			_, _ = w.Write([]byte(resource))
		}
	}))
	t.Cleanup(api.Close)
	asService(t, serviceIDP(t).URL, api.URL, serviceSecret)

	line := func(label, value string) string { return fmt.Sprintf("  %-12s %s\n", label+":", value) }
	for _, c := range []struct {
		args []string
		want string
	}{
		{
			[]string{"show", "412", "--fields", "header"},
			"#412 Rename the flag\n" + line("status", "open") + line("conditions", "Ready ✓ NothingBlocks") +
				line("claim", "(none)") + line("owners", "slate/records/400") + "\nDescription:\n  (none)\n",
		},
		{[]string{"show", "412", "--fields", "spec.title"}, "Rename the flag\n"},
		{[]string{"issues", "show", "412", "--fields", "status.claim"}, "(none)\n"},
		{[]string{"totals", "--fields", "worklog_count"}, "3\n"},
	} {
		asked = nil
		printed, err := runService(t, c.args...)
		if err != nil || printed != c.want {
			t.Errorf("slate %s printed %q, %v; want %q", strings.Join(c.args, " "), printed, err, c.want)
		}
		if want := c.args[len(c.args)-1]; len(asked) != 1 || !strings.HasSuffix(asked[0], " "+want) {
			t.Errorf("slate %s asked %v, want one read with fields=%s", strings.Join(c.args, " "), asked, want)
		}
	}

	_, err := runService(t, "show", "412", "--fields", "spec.nonesuch")
	if exitCodeFor(err) != 2 || !strings.Contains(err.Error(), "names no field") {
		t.Errorf("an unknown path returned %v, exit %d; want the API's reason, exit 2", err, exitCodeFor(err))
	}
}
