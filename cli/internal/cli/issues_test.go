package cli

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/url"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/prompt"
)

// Every refusal that needs no server state is decided before the client
// exists, so it exits 2 even with the API unreachable.
func TestIssues_AUsageRefusalDoesNotWaitOnTheNetwork(t *testing.T) {
	cases := []struct {
		name string
		args []string
	}{
		{"a queue flag beside a named record", []string{"claims", "hold", "412", "--repo", "webapp"}},
		{"a hold naming a record and --next", []string{"claims", "hold", "412", "--next"}},
		{"a hold naming neither", []string{"claims", "hold"}},
		{"a claim shorter than a minute", []string{"claims", "hold", "--next", "--minutes", "0"}},
		{"a claim with no holder", []string{"claims", "hold", "--next", "--holder", ""}},
		{"an unknown claim state", []string{"claims", "list", "--state", "held"}},
		{"an idea edit changing nothing", []string{"ideas", "edit", "1860"}},
		{"a promotion into a closed status", []string{"ideas", "promote", "1860", "--status", "completed"}},
		{"a flag of the other kind on a promotion", []string{"ideas", "promote", "1860", "--to", "issue", "--summary", "x"}},
		{"a cancel with no reason", []string{"issues", "cancel", "412"}},
		{"a comment given twice", []string{"comments", "add", "412", "shipped", "--body", "shipped"}},
		{"an edit changing nothing", []string{"issues", "edit", "412"}},
		{"emptying the title", []string{"issues", "edit", "412", "--title", ""}},
		{"a label beside an empty one", []string{"issues", "edit", "412", "--label", "area-api", "--label", ""}},
		{"a deferral that is not a day", []string{"issues", "edit", "412", "--deferred-until", "tomorrow"}},
		{"an unknown type", []string{"issues", "edit", "412", "--type", "epic"}},
		{"a description given inline and as a file", []string{"issues", "edit", "412", "--description", "x", "--description-file", "-"}},
		{"a title missing with no terminal", []string{"issues", "create", "--no-input"}},
		{"a new issue already closed", []string{"issues", "create", "--title", "x", "--status", "completed"}},
		{"an unknown status", []string{"issues", "list", "--status", "done"}},
		{"an unknown priority", []string{"issues", "list", "--priority", "extreme"}},
		{"a reorder with no neighbor", []string{"issues", "reorder", "412"}},
		{"an unknown step", []string{"next", "--step", "ship"}},
		{"a reorder with both neighbors", []string{"issues", "reorder", "412", "--before", "1", "--after", "2"}},
		{"a negative tree depth", []string{"dependencies", "tree", "--depth", "-1"}},
		{"an initiative dropped with no reason", []string{"initiatives", "drop", "Ship it"}},
		{"a label edit changing nothing", []string{"labels", "edit", "area-api"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			// An unknown verb exits 2 as well, so a row naming one would pass.
			if found, _, err := NewRootCommand().Find(tc.args); err != nil || found.HasSubCommands() {
				t.Fatalf("%v reaches no command: %v", tc.args, err)
			}
			unreachableAPI(t)
			if code := runTree(t, tc.args...); code != 2 {
				t.Errorf("exit code = %d, want 2", code)
			}
		})
	}
}

func parsedEdit(t *testing.T, args ...string) (*issueEditFlags, *cobra.Command) {
	t.Helper()
	v := &issueEditFlags{}
	cmd := &cobra.Command{}
	v.register(cmd)
	if err := cmd.ParseFlags(args); err != nil {
		t.Fatalf("ParseFlags(%v): %v", args, err)
	}
	return v, cmd
}

// An empty --deferred-until, --waits-on-event or --initiative goes out as a null. An empty
// --label goes out as an empty list, because the API answers a null labels
// with 422.
func TestIssueEdit_EmptyValuesClearEachFieldItsOwnWay(t *testing.T) {
	v, cmd := parsedEdit(t, "--deferred-until", "", "--waits-on-event", "", "--initiative", "", "--label", "")
	in, clear, err := v.update(cmd)
	if err != nil {
		t.Fatalf("update: %v", err)
	}
	if strings.Join(clear, ",") != "deferred_until_date,initiative,waits_on_event" {
		t.Errorf("clear = %v, want the deferral, the initiative and the event", clear)
	}
	if in.Labels == nil || len(*in.Labels) != 0 {
		t.Errorf("labels = %v, want an empty list", in.Labels)
	}
	if in.DeferredUntilDate != nil || in.Initiative != nil {
		t.Errorf("a cleared field also went in the body: %+v", in)
	}
}

// Two sessions on one machine must not share a holder, because a hold under a
// name that already holds the record goes through as already held. The prefix is
// the kind of actor, which is what a reader filters a person's work from a
// worker's by.
func TestActorIdentity_NamesTheKindOfActorBeforeWhoItIs(t *testing.T) {
	cases := []struct {
		name, session, attended, worker, want string
	}{
		{"a session someone attends", "2c3201ae", "1", "", "claude-code/2c3201ae"},
		{"an older session that does not say", "2c3201ae", "", "", "claude-code/2c3201ae"},
		{"a session nobody attends", "2c3201ae", "0", "", "claude-code-unattended/2c3201ae"},
		{"a session a named worker started", "2c3201ae", "0", "fix@scheduler", "claude-code-unattended/fix@scheduler/2c3201ae"},
		{"a named worker running slate itself", "", "", "runner-update@scheduler", "worker/runner-update@scheduler"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			t.Setenv("CLAUDE_CODE_SESSION_ID", c.session)
			t.Setenv("CLAUDE_CODE_SESSION_ATTENDED", c.attended)
			t.Setenv(actorWorkerEnv, c.worker)
			if got := actorIdentity(); got != c.want {
				t.Errorf("actorIdentity() = %q, want %q", got, c.want)
			}
		})
	}
}

func TestActorIdentity_IsThePersonOutsideASessionOrAWorker(t *testing.T) {
	t.Setenv("CLAUDE_CODE_SESSION_ID", "")
	t.Setenv(actorWorkerEnv, "")
	t.Setenv("USER", "chris")
	if got := actorIdentity(); !strings.HasPrefix(got, "chris") {
		t.Errorf("actorIdentity() = %q outside a session, want the user", got)
	}
}

// A Claude Code session closing an issue: the PATCH names the session unless
// --closed-by names someone else or is emptied.
func TestIssues_CompleteAndCancelSendWhoIsClosingInTheirPatch(t *testing.T) {
	t.Setenv("CLAUDE_CODE_SESSION_ID", "2c3201ae")
	t.Setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
	t.Setenv(actorWorkerEnv, "")
	verbs := [][]string{{"issues", "complete", "412"}, {"issues", "cancel", "412", "--reason", "superseded"}}
	cases := []struct {
		flags []string
		want  *string
	}{
		{nil, ptr("claude-code/2c3201ae")},
		{[]string{"--closed-by", "chris@desk"}, ptr("chris@desk")},
		{[]string{"--closed-by", ""}, nil},
	}
	for _, verb := range verbs {
		for _, c := range cases {
			args := append(slices.Clone(verb), c.flags...)
			t.Run(strings.Join(args, " "), func(t *testing.T) {
				var patch map[string]any
				api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
					if r.Method == http.MethodPatch {
						_ = json.NewDecoder(r.Body).Decode(&patch)
					}
					w.Header().Set("Content-Type", "application/json")
					_, _ = w.Write([]byte(`{"id":"019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b","number":412,"title":"t","status":"open"}`))
				}))
				t.Cleanup(api.Close)
				handToken(t, api.URL, "handed-access-token")

				if _, err := runService(t, args...); err != nil {
					t.Fatalf("run: %v", err)
				}
				if patch == nil {
					t.Fatal("sent no PATCH")
				}
				got, sent := patch["closed_by"]
				switch {
				case c.want == nil && sent:
					t.Errorf("sent closed_by %v, want it left out", got)
				case c.want != nil && got != *c.want:
					t.Errorf("sent closed_by %v, want %q", got, *c.want)
				}
			})
		}
	}
}

// Reading what attended sessions finished: --closed-by reaches the API as the
// prefix it matches on.
func TestIssues_ListClosedBySendsThePrefixToMatch(t *testing.T) {
	var query url.Values
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		query = r.URL.Query()
		answerAsAsked(w, r)
		_, _ = w.Write([]byte(`{"items": []}`))
	}))
	t.Cleanup(api.Close)
	asService(t, serviceIDP(t).URL, api.URL, serviceSecret)

	if _, err := runService(t, "issues", "list", "--status", "completed", "--closed-by", "claude-code/", "--json"); err != nil {
		t.Fatalf("run: %v", err)
	}
	if got := query.Get("closed_by"); got != "claude-code/" {
		t.Errorf("sent closed_by %q, want claude-code/", got)
	}
}

func TestClosedNote_SaysWhenAndWhoWhereEachIsKnown(t *testing.T) {
	now := time.Date(2026, 10, 7, 12, 0, 0, 0, time.Local)
	closed := now.Add(-time.Hour)
	who := "claude-code/2c3201ae"
	cases := []struct {
		name  string
		issue api.Issue
		want  string
	}{
		{"open", api.Issue{}, ""},
		{"closed by a known actor", api.Issue{ClosedTS: &closed, ClosedBy: &who}, "11:00 by claude-code/2c3201ae"},
		{"closed before anyone was recorded", api.Issue{ClosedTS: &closed}, "11:00"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := closedNote(c.issue, now); got != c.want {
				t.Errorf("closedNote() = %q, want %q", got, c.want)
			}
		})
	}
}

func TestIssueStateNotes_SayWhyAnIssueWaits(t *testing.T) {
	now := time.Date(2026, 10, 7, 12, 0, 0, 0, time.Local)
	later := now.Add(2 * time.Hour)
	tomorrow := now.AddDate(0, 0, 1).Format(dayLayout)
	yesterday := now.AddDate(0, 0, -1).Format(dayLayout)
	issue := api.Issue{
		Status:            api.IssueStatusOpen,
		Claim:             &api.Claim{Holder: "claude-code/abc", ExpiresTS: later, State: api.ClaimStateLive},
		DeferredUntilDate: &tomorrow,
		WaitsOnEvent:      ptr("ty ships a Stable release"),
		BlockedBy: []api.Blocker{
			{Number: 411},
			{Number: 498, ThroughInitiative: ptr(520)},
		},
		OpenChildCount: 1,
	}
	want := "claimed by claude-code/abc until 14:00; blocked by #411; #498 through initiative #520; deferred until " + tomorrow + "; waits on event: ty ships a Stable release; 1 open child"
	if got := strings.Join(issueStateNotes(issue, now), "; "); got != want {
		t.Errorf("notes = %q\nwant    %q", got, want)
	}

	issue.DeferredUntilDate = &yesterday
	issue.WaitsOnEvent = nil
	issue.Claim.State = api.ClaimStateExpired
	issue.BlockedBy = nil
	issue.OpenChildCount = 0
	if got := strings.Join(issueStateNotes(issue, now), "; "); got != "claim by claude-code/abc expired" {
		t.Errorf("notes = %q, want only the expired claim", got)
	}

	issue.Status = api.IssueStatusCompleted
	if notes := issueStateNotes(issue, now); len(notes) != 0 {
		t.Errorf("a closed issue carried notes %v", notes)
	}
}

// An older API answers no band, and printing that as unscored would read as a
// judgment the API never made.
func TestBandCell_StarsAnInheritedScoreAndDashesAMissingBand(t *testing.T) {
	from := 1491
	if got := bandCell("week", &from); got != "week*" {
		t.Errorf("inherited = %q, want week*", got)
	}
	if got := bandCell("", nil); got != "—" {
		t.Errorf("none = %q, want a dash", got)
	}
}

func TestReinvocation_KeepsTheFiltersItWidens(t *testing.T) {
	cmd := findCommand(t, "issues", "list")
	if err := cmd.ParseFlags([]string{"--repo", "", "--blocked=false", "--label", "area-cli", "--json"}); err != nil {
		t.Fatalf("ParseFlags: %v", err)
	}
	want := "slate issues list --blocked=false --label area-cli --repo '' --status all"
	if got := reinvocation(cmd, "--status all"); got != want {
		t.Errorf("reinvocation = %q\nwant          %q", got, want)
	}
}

func TestIssueCreateFields_OffersEveryInitiativeThatTakesIssues(t *testing.T) {
	t.Setenv("SLATE_REPOS_REGISTRY", filepath.Join(t.TempDir(), "repos.json"))
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path != "/api/v1/initiatives" {
			_, _ = w.Write([]byte(`{}`))
			return
		}
		if got := r.URL.Query().Get("status"); got != "all" {
			t.Errorf("listed initiatives with status %q, want all", got)
		}
		_, _ = w.Write([]byte(`[
			{"id":"a","number":1,"name":"Ship it","status":"active"},
			{"id":"b","number":2,"name":"Parked idea","status":"someday"},
			{"id":"d","number":4,"name":"Done work","status":"completed"},
			{"id":"e","number":5,"name":"Abandoned","status":"dropped"}
		]`))
	}))
	t.Cleanup(srv.Close)

	fields, err := issueCreateFields(context.Background(), api.New(srv.URL, srv.Client()), NewRootCommand(), func(string) bool { return true })
	if err != nil {
		t.Fatalf("issueCreateFields: %v", err)
	}
	field := fields[slices.IndexFunc(fields, func(f prompt.Field) bool { return f.Key == "initiative" })]
	if want := []string{"1 Ship it", "2 Parked idea"}; !slices.Equal(field.Choices, want) {
		t.Errorf("initiative choices = %v, want %v", field.Choices, want)
	}
	if got, err := field.Validate("parked idea"); err != nil || got != "Parked idea" {
		t.Errorf("a someday initiative's name = %q, %v, want it accepted", got, err)
	}
	if _, err := field.Validate("Done work"); err == nil {
		t.Error("a completed initiative's name was accepted, want it refused")
	}
}

// A service files a capture marked now with its person's pin, and a half pin
// is refused before any request.
func TestIssuesCreate_CarriesAPersonsPinWithTheRefThatCarriedIt(t *testing.T) {
	t.Setenv("SLATE_REPOS_REGISTRY", filepath.Join(t.TempDir(), "repos.json"))
	var sent map[string]any
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v1/initiatives":
			_, _ = w.Write([]byte(`[]`))
		case "/api/v1/issues":
			_ = json.NewDecoder(r.Body).Decode(&sent)
			_, _ = w.Write([]byte(`{"issue":{"number":2900,"title":"t","status":"incoming"}}`))
		default:
			_, _ = w.Write([]byte(`{}`))
		}
	}))
	t.Cleanup(srv.Close)
	asService(t, serviceIDP(t).URL, srv.URL, serviceSecret)
	filing := []string{"issues", "create", "--title", "t", "--status", "incoming", "--session", ""}

	if _, err := runService(t, append(filing, "--pin-for", "chris", "--pin-via", "capture/01a1b689")...); err != nil {
		t.Fatalf("issues create: %v", err)
	}
	if sent["pin_for"] != "chris" || sent["pin_via"] != "capture/01a1b689" {
		t.Errorf("sent pin_for %v and pin_via %v, want chris and capture/01a1b689", sent["pin_for"], sent["pin_via"])
	}

	sent = nil
	_, err := runService(t, append(filing, "--pin-for", "chris")...)
	if exitCodeFor(err) != 2 || sent != nil {
		t.Errorf("--pin-for alone = %v with %v sent, want a usage error before any request", err, sent)
	}
}

// An issue filed into an initiative answers with the initiative's pursuits,
// which no --pursuit sent, so the filing succeeds without a pursuit error.
func TestIssuesCreate_InAnInitiativeAnswersItsPursuitsWithoutError(t *testing.T) {
	t.Setenv("SLATE_REPOS_REGISTRY", filepath.Join(t.TempDir(), "repos.json"))
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v1/initiatives":
			_, _ = w.Write([]byte(`[{"number":4769,"name":"Self-healing hosts","status":"active"}]`))
		case "/api/v1/issues":
			_, _ = w.Write([]byte(`{"issue":{"number":5237,"title":"t","status":"open",` +
				`"initiative":{"number":4769,"name":"Self-healing hosts"},` +
				`"pursuits":[{"number":2986,"name":"Self-Healing Fleet"}]}}`))
		default:
			_, _ = w.Write([]byte(`{}`))
		}
	}))
	t.Cleanup(srv.Close)
	asService(t, serviceIDP(t).URL, srv.URL, serviceSecret)

	out, err := runService(t, "issues", "create", "--title", "t", "--initiative", "4769", "--session", "")
	if err != nil {
		t.Fatalf("issues create into an initiative: %v", err)
	}
	if !strings.Contains(out, "Filed #5237") {
		t.Errorf("printed %q, want it to name #5237", out)
	}
}

// An issue a session files links to the issue the session's worklog is on,
// unless the flag names another or none.
func TestIssuesCreate_DiscoveredFromDefaultsToTheSessionsIssue(t *testing.T) {
	t.Setenv("SLATE_REPOS_REGISTRY", filepath.Join(t.TempDir(), "repos.json"))
	t.Setenv(claudeCodeSessionEnv, "s1")
	issueWorklog := `{"name":"2857.1","record_number":2857,"sequence":1,"record":{"number":2857,"kind":"issue","title":"t","status":"open"},"state":"live","stage":"started"}`
	var (
		current string
		sent    map[string]any
	)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v1/worklogs/current":
			if current == "" {
				t.Errorf("asked for the worklog of session %q", r.URL.Query().Get("session"))
			}
			_, _ = w.Write([]byte(current))
		case "/api/v1/initiatives":
			_, _ = w.Write([]byte(`[]`))
		case "/api/v1/issues":
			_ = json.NewDecoder(r.Body).Decode(&sent)
			found := "null"
			if ref, ok := sent["discovered_from"].(string); ok {
				found = `{"number":` + ref + `}`
			}
			_, _ = w.Write([]byte(`{"issue":{"number":2900,"title":"t","status":"open","discovered_from":` + found + `}}`))
		default:
			_, _ = w.Write([]byte(`{}`))
		}
	}))
	t.Cleanup(srv.Close)
	asService(t, serviceIDP(t).URL, srv.URL, serviceSecret)

	for _, c := range []struct {
		name, current string
		args          []string
		want          string
	}{
		{"the session's issue", issueWorklog, nil, "2857"},
		{"a named issue wins", issueWorklog, []string{"--discovered-from", "412"}, "412"},
		{"an empty flag sets none", issueWorklog, []string{"--discovered-from", ""}, ""},
		{"a worklog on an initiative", strings.Replace(issueWorklog, `"kind":"issue"`, `"kind":"initiative"`, 1), nil, ""},
		{"no live worklog", `null`, nil, ""},
		{"no session", "", []string{"--session", ""}, ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			current, sent = c.current, nil
			out, err := runService(t, append([]string{"issues", "create", "--title", "t"}, c.args...)...)
			if err != nil {
				t.Fatalf("issues create: %v", err)
			}
			if got, _ := sent["discovered_from"].(string); got != c.want {
				t.Errorf("sent discovered_from %q, want %q", got, c.want)
			}
			if c.want != "" && !strings.Contains(out, "found in #"+c.want) {
				t.Errorf("printed %q, want it to name #%s", out, c.want)
			}
		})
	}
}

func TestIssueTrees_HideFinishedWorkByDefault(t *testing.T) {
	byID := map[string]treeRecord{
		"a": {ID: "a", Kind: api.RecordKindIssue, Status: api.IssueStatusCompleted},
		"b": {ID: "b", Kind: api.RecordKindIssue, Status: api.IssueStatusCanceled},
		"c": {ID: "c", Kind: api.RecordKindIssue, Status: api.IssueStatusOpen},
		"d": {ID: "d", Kind: api.RecordKindInitiative, Status: "active"},
		"e": {ID: "e", Kind: api.RecordKindInitiative, Status: api.InitiativeStatusDropped},
	}
	if treeMatches([]string{"a", "b", "e"}, byID, "", nil) {
		t.Error("a finished tree was kept by default")
	}
	if !treeMatches([]string{"a", "c"}, byID, "", nil) {
		t.Error("a tree with open work was hidden")
	}
	if !treeMatches([]string{"d", "e"}, byID, "", nil) {
		t.Error("a tree waiting on an active initiative was hidden")
	}
	if !treeMatches([]string{"a", "b"}, byID, api.IssueStatusAll, nil) {
		t.Error("--status all hid a finished tree")
	}
}
