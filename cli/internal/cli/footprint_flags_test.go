package cli

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// Each --repo and --path form, and the footprint each one sends: a bare path in
// the one repo, a path naming its repo, a bare path among two repos, and an
// issue whose answer carries repo and paths but no footprint, as an API
// release before footprints answers. Every write sends footprint alone, and
// an edit keeps a commit's member, which the post-commit hook adds, by naming
// it there.
func TestPathFlagForms(t *testing.T) {
	t.Setenv("SLATE_REPOS_REGISTRY", filepath.Join(t.TempDir(), "repos.json"))
	issueWith := func(webJoinedBy string) string {
		return `{"number":412,"title":"t","status":"open","repo":"api","paths":["src/x.py"],"footprint":[` +
			`{"repo":"api","paths":["src/x.py"],"joined_by":"declared","is_declared":true,"joined_ts":"2026-12-01T00:00:00Z"},` +
			`{"repo":"web","paths":["ui/y.ts"],"joined_by":"` + webJoinedBy + `","is_declared":` + strconv.FormatBool(webJoinedBy == "declared") + `,"joined_ts":"2026-12-02T00:00:00Z"}]}`
	}
	committedWeb, declaredWeb := issueWith("a1b2c3d"), issueWith("declared")
	cases := []struct {
		name  string
		args  []string
		issue string
		sent  string
		error string
	}{
		{
			name: "a bare path in the one repo",
			args: []string{"issues", "create", "--title", "t", "--session", "", "--repo", "api", "--path", "src/x.py"},
			sent: `{"footprint":[{"paths":["src/x.py"],"repo":"api"}]}`,
		},
		{
			name: "a path naming its repo among two",
			args: []string{"issues", "create", "--title", "t", "--session", "", "--repo", "api", "--repo", "web", "--path", "api:src/x.py", "--path", "web:ui/y.ts"},
			sent: `{"footprint":[{"paths":["src/x.py"],"repo":"api"},{"paths":["ui/y.ts"],"repo":"web"}]}`,
		},
		{
			name:  "a bare path among two repos",
			args:  []string{"issues", "create", "--title", "t", "--session", "", "--repo", "api", "--repo", "web", "--path", "src/x.py"},
			error: `write it as <repo>:<path>, such as api:src/x.py`,
		},
		{
			name:  "a --repo replacing two members",
			args:  []string{"issues", "edit", "412", "--repo", "api", "--repo", "docs"},
			issue: committedWeb,
			sent:  `{"footprint":[{"paths":["src/x.py"],"repo":"api"},{"repo":"docs"}]}`,
		},
		{
			name:  "a bare path on an issue declaring one repo beside a commit's",
			args:  []string{"issues", "edit", "412", "--path", "src/z.py"},
			issue: committedWeb,
			sent:  `{"footprint":[{"paths":["src/z.py"],"repo":"api"},{"paths":["ui/y.ts"],"repo":"web"}]}`,
		},
		{
			name:  "a bare path on an issue declaring two repos",
			args:  []string{"issues", "edit", "412", "--path", "src/z.py"},
			issue: declaredWeb,
			error: `the issue declares api, web; write it as <repo>:<path>`,
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			var sent map[string]any
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				switch {
				case r.Method == http.MethodGet && r.URL.Path == "/api/v1/issues/412":
					_, _ = w.Write([]byte(c.issue))
				case r.Method == http.MethodPatch && r.URL.Path == "/api/v1/issues/412":
					_ = json.NewDecoder(r.Body).Decode(&sent)
					answerAsAsked(w, r)
					_, _ = w.Write([]byte(`{"resource":{"metadata":{"identifiers":{"slate-record":412}},"spec":{"title":"t"},"status":{"state":"open"}},"side_effects":[],"warnings":[]}`))
				case r.Method != http.MethodGet && strings.HasPrefix(r.URL.Path, "/api/v1/issues"):
					_ = json.NewDecoder(r.Body).Decode(&sent)
					_, _ = w.Write([]byte(`{"issue":{"number":412,"title":"t","status":"open"},"side_effects":[],"warnings":[]}`))
				case r.URL.Path == "/api/v1/initiatives":
					_, _ = w.Write([]byte(`[]`))
				default:
					_, _ = w.Write([]byte(`{}`))
				}
			}))
			t.Cleanup(server.Close)
			handToken(t, server.URL, "handed-access-token")

			_, err := runTreeOut(t, append(c.args, "--no-input")...)
			if c.error != "" {
				if exitCodeFor(err) != 2 || !strings.Contains(err.Error(), c.error) || sent != nil {
					t.Fatalf("%v = %v with %v sent, want a usage error naming %q before any write", c.args, err, sent, c.error)
				}
				return
			}
			if err != nil {
				t.Fatalf("%v: %v", c.args, err)
			}
			footprint := map[string]any{}
			for _, key := range []string{"repo", "paths", "footprint"} {
				if value, ok := sent[key]; ok {
					footprint[key] = value
				}
			}
			if got, _ := json.Marshal(footprint); string(got) != c.sent {
				t.Errorf("%v sent %s, want %s", c.args, got, c.sent)
			}
		})
	}
}
