package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"

	"github.com/datapointchris/goselfupdate/autoupdate"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/config"
)

const (
	serviceClientID = "slate-svc-worker"
	serviceSecret   = "service-secret"
)

// readAPIDocument decodes a file tests/api/test_client_scopes.py writes.
func readAPIDocument(t *testing.T, name string, into any) {
	t.Helper()
	raw, err := os.ReadFile("../../../tests/api/testdata/" + name)
	if err != nil {
		t.Fatalf("read %s — run tests/api/test_client_scopes.py to write it: %v", name, err)
	}
	if err := json.Unmarshal(raw, into); err != nil {
		t.Fatalf("decode %s: %v", name, err)
	}
}

// apiScopeTable is the API's routes by scope.
func apiScopeTable(t *testing.T) map[string][]string {
	t.Helper()
	var reaches map[string][]string
	readAPIDocument(t, "client-scopes.json", &reaches)
	return reaches
}

// serviceIDP is scopedIDP for a client registered for every scope the API lists.
func serviceIDP(t *testing.T) *httptest.Server {
	t.Helper()
	return scopedIDP(t, provider{held: slices.Collect(maps.Keys(apiScopeTable(t)))})
}

// provider is how a fake identity provider answers serviceClientID.
type provider struct {
	held []string
	// narrows grants the held part of a request naming a scope the client
	// lacks, as RFC 6749 §3.3 allows, where Authelia refuses it with
	// invalid_scope.
	narrows bool
	// failing is a scope whose every request the provider answers with a 500.
	failing string
}

// scopedIDP grants serviceClientID, presenting serviceSecret in a Basic header,
// a token for the scopes it asks that p holds. The response names what it
// granted, and the token is that list.
func scopedIDP(t *testing.T, p provider) *httptest.Server {
	t.Helper()
	var srv *httptest.Server
	mux := http.NewServeMux()
	mux.HandleFunc("/.well-known/openid-configuration", func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]string{"issuer": srv.URL, "token_endpoint": srv.URL + "/token"})
	})
	mux.HandleFunc("/token", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		id, secret, ok := r.BasicAuth()
		if !ok || id != serviceClientID || secret != serviceSecret {
			w.WriteHeader(http.StatusUnauthorized)
			_, _ = w.Write([]byte(`{"error":"invalid_client"}`))
			return
		}
		if r.FormValue("grant_type") != "client_credentials" {
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte(`{"error":"unsupported_grant_type"}`))
			return
		}
		asked := strings.Fields(r.FormValue("scope"))
		if p.failing != "" && slices.Contains(asked, p.failing) {
			w.WriteHeader(http.StatusInternalServerError)
			return
		}
		granted := []string{}
		for _, scope := range asked {
			switch {
			case slices.Contains(p.held, scope):
				granted = append(granted, scope)
			case !p.narrows:
				w.WriteHeader(http.StatusBadRequest)
				_ = json.NewEncoder(w).Encode(map[string]string{
					"error": "invalid_scope", "error_description": "The OAuth 2.0 Client is not allowed to request scope '" + scope + "'.",
				})
				return
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"access_token": tokenFor(granted), "token_type": "bearer", "expires_in": 300, "scope": strings.Join(granted, " "),
		})
	})
	srv = httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	return srv
}

// tokenFor is the access token scopedIDP issues for scopes, which carries them
// so a fake API can gate on them as the real one does.
func tokenFor(scopes []string) string { return "scopes:" + strings.Join(scopes, ",") }

// tokenScopes reads back the scopes an Authorization header's token carries.
func tokenScopes(authorization string) []string {
	carried, _ := strings.CutPrefix(authorization, "Bearer scopes:")
	return strings.FieldsFunc(carried, func(r rune) bool { return r == ',' })
}

// asService points slate at idp and api as serviceClientID holding secret, with a
// state directory the test can inspect afterwards.
func asService(t *testing.T, idp, api, secret string) string {
	t.Helper()
	state := t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	configure(t, api, idp, serviceClientID)
	t.Setenv(config.ClientSecretEnv, secret)
	return state
}

// handToken points slate at api with a token_command handing token, the
// credential that asks no grant of slate's own.
func handToken(t *testing.T, api, token string) {
	t.Helper()
	root := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", root)
	command := filepath.Join(root, "hand-token")
	script := fmt.Sprintf("#!/bin/sh\necho '{\"access_token\": %q, \"expires_in\": 300}'\n", token)
	if err := os.WriteFile(command, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, "slate"), 0o700); err != nil {
		t.Fatal(err)
	}
	content := fmt.Sprintf("api = %q\nclient_id = %q\ntoken_command = [%q]\n", api, serviceClientID, command)
	if err := os.WriteFile(filepath.Join(root, "slate", "config.toml"), []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

func runService(t *testing.T, args ...string) (string, error) {
	t.Helper()
	original := os.Args
	os.Args = append([]string{"slate"}, args...)
	t.Cleanup(func() { os.Args = original })
	root := NewRootCommand()
	var out bytes.Buffer
	root.SetOut(&out)
	root.SetErr(&bytes.Buffer{})
	err := run(root, autoupdate.Config{Suppress: true})
	return out.String(), err
}

func TestService_SearchCarriesATokenForItsOwnScopeAndStoresNothing(t *testing.T) {
	var authorization string
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		authorization = r.Header.Get("Authorization")
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`[]`))
	}))
	t.Cleanup(api.Close)
	state := asService(t, serviceIDP(t).URL, api.URL, serviceSecret)

	if _, err := runService(t, "search", "sync"); err != nil {
		t.Fatalf("search as a service: %v", err)
	}
	if want := "Bearer " + tokenFor([]string{scopeRecordsRead}); authorization != want {
		t.Errorf("the API saw Authorization %q, want %q", authorization, want)
	}
	entries, _ := os.ReadDir(state)
	if len(entries) != 0 {
		t.Errorf("a service run wrote %v under its state directory, want nothing stored", entries)
	}
}

// Each refusal names what fixes it, and none suggests a login a service cannot make.
func TestService_ARefusalNamesWhatFixesIt(t *testing.T) {
	for _, refusal := range []struct {
		name    string
		narrows bool
		held    []string
		secret  string
		args    []string
		want    []string
	}{
		{"a wrong secret", false, serviceScopes, "wrong-secret", []string{"search", "sync"}, []string{"SLATE_CLIENT_SECRET"}},
		{
			"a scope the client lacks", false,
			[]string{scopeRecordsRead},
			serviceSecret,
			[]string{"issues", "complete", "412"},
			[]string{serviceClientID, scopeIssuesClose, "slate issues complete", "not allowed to request scope"},
		},
		{
			"a grant narrowed past the command's scopes", true,
			[]string{scopeRecordsRead},
			serviceSecret,
			[]string{"issues", "complete", "412"},
			[]string{serviceClientID, scopeIssuesClose, "slate issues complete"},
		},
		{"a command no scope reaches", false, serviceScopes, serviceSecret, []string{"labels", "create", "area-db"}, []string{"only a person", "slate labels create"}},
	} {
		t.Run(refusal.name, func(t *testing.T) {
			api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				t.Errorf("the API was called with %s", r.Header.Get("Authorization"))
			}))
			t.Cleanup(api.Close)
			asService(t, scopedIDP(t, provider{held: refusal.held, narrows: refusal.narrows}).URL, api.URL, refusal.secret)

			_, err := runService(t, refusal.args...)
			if err == nil || strings.Contains(err.Error(), "auth login") {
				t.Fatalf("got %v, want a refusal suggesting no login", err)
			}
			for _, want := range refusal.want {
				if !strings.Contains(err.Error(), want) {
					t.Errorf("got %q, want it to name %q", err, want)
				}
			}
		})
	}
}

// statusJSON is what `auth status --json` reports of a service.
type statusJSON struct {
	LoggedIn bool   `json:"logged_in"`
	Type     string `json:"type"`
	Session  string `json:"session"`
	Scopes   []struct {
		Scope string `json:"scope"`
		Grant string `json:"grant"`
	} `json:"scopes"`
}

func (s statusJSON) answered(grant string) []string {
	var scopes []string
	for _, answer := range s.Scopes {
		if answer.Grant == grant {
			scopes = append(scopes, answer.Scope)
		}
	}
	return scopes
}

// A service client holds only the scopes its commands need, so status asks for
// each alone and reports each answer, and auth token asks for all it holds.
func TestService_StatusListsTheScopesTheClientHolds(t *testing.T) {
	held := []string{scopeRecordsRead, scopeClaimsHold}
	for _, live := range []struct {
		name       string
		provider   provider
		granted    []string
		unanswered []string
	}{
		{"a provider refusing an unheld scope", provider{held: held}, held, nil},
		{"a provider narrowing to the held scopes", provider{held: held, narrows: true}, held, nil},
		{"a provider failing its answer for one held scope", provider{held: held, failing: scopeClaimsHold}, held[:1], held[1:]},
	} {
		t.Run(live.name, func(t *testing.T) {
			asService(t, scopedIDP(t, live.provider).URL, "http://127.0.0.1:9", serviceSecret)
			out, err := runService(t, "auth", "status", "--json")
			var report statusJSON
			if err != nil || json.Unmarshal([]byte(out), &report) != nil || !report.LoggedIn || report.Type != "service_account" || report.Session != "live" {
				t.Errorf("status: err %v, output %s, want logged in, service_account and live", err, out)
			}
			if got := report.answered("granted"); !slices.Equal(got, live.granted) {
				t.Errorf("status found %v granted, want %v", got, live.granted)
			}
			if got := report.answered("unknown"); !slices.Equal(got, live.unanswered) {
				t.Errorf("status found %v unanswered, want %v", got, live.unanswered)
			}
			out, err = runService(t, "auth", "token")
			if want := tokenFor(live.granted); err != nil || strings.TrimSpace(out) != want {
				t.Errorf("auth token: err %v, printed %q, want %q", err, out, want)
			}
		})
	}

	// The two refusals have opposite remedies, so --json tells them apart.
	for _, refused := range []struct {
		name     string
		provider provider
		secret   string
		grant    string
		want     string
	}{
		{"a refused secret", provider{held: serviceScopes}, "wrong-secret", "unknown", config.ClientSecretEnv},
		{"a client holding no scope", provider{}, serviceSecret, "refused", "none of slate's scopes"},
	} {
		t.Run(refused.name, func(t *testing.T) {
			asService(t, scopedIDP(t, refused.provider).URL, "http://127.0.0.1:9", refused.secret)
			out, err := runService(t, "auth", "status")
			if exitCodeFor(err) != 1 || !strings.Contains(out, refused.want) || strings.Contains(out, "auth login") {
				t.Errorf("status: exit %d, output %q, want 1 and %q", exitCodeFor(err), out, refused.want)
			}
			out, _ = runService(t, "auth", "status", "--json")
			var report statusJSON
			if err := json.Unmarshal([]byte(out), &report); err != nil || len(report.answered(refused.grant)) != len(serviceScopes) {
				t.Errorf("status --json: %s, want every scope answered %s", out, refused.grant)
			}
			_, err = runService(t, "auth", "token")
			if exitCodeFor(err) != statusCredentialRefused || !strings.Contains(err.Error(), serviceClientID) || !strings.Contains(err.Error(), refused.want) {
				t.Errorf("auth token: exit %d, %v, want %d and it to name %s and %q", exitCodeFor(err), err, statusCredentialRefused, serviceClientID, refused.want)
			}
		})
	}
}

// A service stores no token, so with the provider down its next command fails
// too. A job gating on status has to see that.
func TestService_StatusWithTheProviderDownExitsOne(t *testing.T) {
	asService(t, "http://127.0.0.1:9", "http://127.0.0.1:9", serviceSecret)
	out, err := runService(t, "auth", "status", "--json")
	var report struct {
		LoggedIn bool   `json:"logged_in"`
		Session  string `json:"session"`
	}
	if exitCodeFor(err) != 1 || json.Unmarshal([]byte(out), &report) != nil || report.LoggedIn || report.Session != "unverified" {
		t.Errorf("status with the provider down: exit %d, output %s, want 1, not logged in, unverified", exitCodeFor(err), out)
	}
}

func TestService_LoginAndLogoutAreRefused(t *testing.T) {
	asService(t, serviceIDP(t).URL, "http://127.0.0.1:9", serviceSecret)
	for _, verb := range []string{"login", "logout"} {
		_, err := runService(t, "auth", verb)
		if err == nil || !strings.Contains(err.Error(), "SLATE_CLIENT_SECRET") {
			t.Errorf("auth %s: got %v, want it refused with the secret named", verb, err)
		}
	}
}

func TestService_ARouteOutsideTheScopeReportsTheAPIsMessage(t *testing.T) {
	message := "Access denied: Route is outside this client's scopes; they reach only GET /api/v1/issues"
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusForbidden)
		_ = json.NewEncoder(w).Encode(map[string]string{"error": "Forbidden", "message": message})
	}))
	t.Cleanup(api.Close)
	asService(t, serviceIDP(t).URL, api.URL, serviceSecret)

	_, err := runService(t, "search", "sync")
	if err == nil || !strings.Contains(err.Error(), serviceClientID) || !strings.Contains(err.Error(), message) || strings.Contains(err.Error(), "auth login") {
		t.Errorf("got %v, want the client and the API's message whole, and no login suggested", err)
	}
}

// A rejection is worded from the deployment the client was built from, so
// under --api it names that API rather than the config file's.
func TestService_ARejectedTokenNamesTheAPIItWasSentTo(t *testing.T) {
	idp := serviceIDP(t)
	var api *httptest.Server
	api = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/.well-known/oauth-protected-resource" {
			_ = json.NewEncoder(w).Encode(map[string]any{"resource": api.URL, "authorization_servers": []string{idp.URL}})
			return
		}
		w.WriteHeader(http.StatusUnauthorized)
	}))
	t.Cleanup(api.Close)
	asService(t, idp.URL, "http://127.0.0.1:9", serviceSecret)

	_, err := runService(t, "search", "sync", "--api", api.URL)
	if err == nil || !strings.Contains(err.Error(), api.URL+" rejected the token issued to service client "+serviceClientID) {
		t.Errorf("got %v, want the --api URL and the client named", err)
	}
}

// scopedBody is one body a scope may send to a route whose handler narrows
// it: only these fields, each of Required, and where each names any, a status
// among Statuses on a record whose status is among From.
type scopedBody struct {
	Fields   []string `json:"fields"`
	Required []string `json:"required"`
	Statuses []string `json:"statuses"`
	From     []string `json:"from"`
}

func (b scopedBody) admits(body map[string]any, heldStatus string) bool {
	for field := range body {
		if !slices.Contains(b.Fields, field) {
			return false
		}
	}
	for _, field := range b.Required {
		if _, sent := body[field]; !sent {
			return false
		}
	}
	status, _ := body["status"].(string)
	return (len(b.Statuses) == 0 || slices.Contains(b.Statuses, status)) && (len(b.From) == 0 || slices.Contains(b.From, heldStatus))
}

// scopeGate admits a request as the API does a client holding one scope: its
// route is among the scope's, and where the handler narrows that route's
// body, one of the bodies the scope may send admits it.
type scopeGate struct {
	routes map[string][]route
	// bodies is keyed by route template, then by scope.
	bodies map[string]map[string][]scopedBody
}

// servedStatus is the status of the record a fake API answers with, which a
// narrowed body reads as the record's status before the write: a default
// answer's status, or a resource's status.state.
func servedStatus(answer string) string {
	var record struct {
		Status json.RawMessage `json:"status"`
	}
	_ = json.Unmarshal([]byte(answer), &record)
	var status string
	if json.Unmarshal(record.Status, &status) == nil {
		return status
	}
	var resource struct {
		State string `json:"state"`
	}
	_ = json.Unmarshal(record.Status, &resource)
	return resource.State
}

type route struct {
	template string
	pattern  *regexp.Regexp
}

func apiScopeGate(t *testing.T) scopeGate {
	t.Helper()
	gate := scopeGate{routes: routePatterns(apiScopeTable(t))}
	readAPIDocument(t, "scoped-bodies.json", &gate.bodies)
	return gate
}

// sentRequest is r's method and path, its body, and the fields the body sets.
func sentRequest(r *http.Request) (request string, raw []byte, fields map[string]any) {
	raw, _ = io.ReadAll(r.Body)
	_ = json.Unmarshal(raw, &fields)
	return r.Method + " " + r.URL.Path, raw, fields
}

func (g scopeGate) admits(scope, request string, body map[string]any, heldStatus string) bool {
	for _, r := range g.routes[scope] {
		if r.pattern.MatchString(request) {
			narrowed, ok := g.bodies[r.template][scope]
			return !ok || slices.ContainsFunc(narrowed, func(b scopedBody) bool { return b.admits(body, heldStatus) })
		}
	}
	return false
}

// routePatterns compiles each scope's route templates. A {name} in them is a
// UUID, a record's number, or a worklog's <number>.<sequence>. Matched as any
// segment, /worklogs/{name} would also take /worklogs/current, which FastAPI
// routes to another handler. A {name:path} is FastAPI's path converter, which
// takes any segments, and an initiative is named by its name. A document and
// an artifact are named by a word under their record, and a label by its
// {slug} of words.
func routePatterns(reaches map[string][]string) map[string][]route {
	reference := `(?:[0-9]+(?:\.[0-9]+)?|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})`
	wildcard := regexp.MustCompile(`\{[^}]*\}`)
	patterns := map[string][]route{}
	for scope, templates := range reaches {
		for _, template := range templates {
			var pattern strings.Builder
			last := 0
			for _, at := range wildcard.FindAllStringIndex(template, -1) {
				pattern.WriteString(regexp.QuoteMeta(template[last:at[0]]))
				switch {
				case strings.HasSuffix(template[at[0]:at[1]], ":path}"):
					pattern.WriteString(".+")
				case strings.HasSuffix(template, "/documents/{record}/{name}") && template[at[0]:at[1]] == "{name}",
					strings.Contains(template, "/artifacts/{record}/{name}") && template[at[0]:at[1]] == "{name}",
					template[at[0]:at[1]] == "{slug}":
					pattern.WriteString(`[a-z][a-z0-9-]*`)
				default:
					pattern.WriteString(reference)
				}
				last = at[1]
			}
			pattern.WriteString(regexp.QuoteMeta(template[last:]))
			patterns[scope] = append(patterns[scope], route{template, regexp.MustCompile("^" + pattern.String() + "$")})
		}
	}
	return patterns
}

// serviceRun is one command run as a service, the body the API answers it, and
// the body each path answers that differs.
type serviceRun struct {
	args   []string
	body   string
	byPath map[string]string
	// setup lays out what a run reads beside the API, such as a forest.
	setup func(t *testing.T)
}

// forestVerbRuns runs each forest verb on a one-member forest, laid out as far as the verb needs.
func forestVerbRuns(heldClaim, worklog, wroteWorklog string) []serviceRun {
	issue := issueResource(
		`{"title":"Carry the change","footprint":[{"repo":"alpha","paths":[],"joined_by":"declared","is_declared":true,"joined_ts":"2026-12-01T00:00:00Z"}]}`,
		`{"state":"open","landing":{"kind":"pull-request","line":"a pull request"}}`)
	linking := map[string]string{"/api/v1/worklogs": "[" + worklog + "]", "/api/v1/worklogs/412.1/links": wroteWorklog}
	laid := func(t *testing.T) string {
		return newForestFixture(t, "alpha").lay(t, "412", "carry-the-change").Dir("alpha")
	}
	committed := func(t *testing.T) string {
		alpha := laid(t)
		commit(t, alpha, "a.txt", "feat: add a")
		return alpha
	}
	opened := func(t *testing.T) {
		alpha := committed(t)
		gitIn(t, alpha, "push", "--quiet", "-u", "origin", "carry-the-change")
		gh := exec.CommandContext(context.Background(), "gh", "pr", "create", "--head", "carry-the-change", "--title", "t", "--body-file", "-")
		gh.Dir, gh.Stdin = alpha, strings.NewReader("b")
		if out, err := gh.CombinedOutput(); err != nil {
			t.Fatalf("gh pr create: %v\n%s", err, out)
		}
	}
	return []serviceRun{
		{args: []string{"issues", "start", "412"}, body: issue, byPath: map[string]string{"/api/v1/claims": heldClaim}, setup: func(t *testing.T) { newForestFixture(t, "alpha") }},
		{args: []string{"issues", "diff", "412"}, body: issue, setup: func(t *testing.T) { committed(t) }},
		{args: []string{"issues", "push", "412"}, body: issue, byPath: linking, setup: func(t *testing.T) { committed(t) }},
		{args: []string{"issues", "review", "412"}, body: issue, byPath: linking, setup: opened},
		{args: []string{"issues", "land", "412"}, body: issue, byPath: linking, setup: opened},
	}
}

// Each command a service may run is run as one, through a provider holding
// every scope the API lists and an API admitting each request as the real one
// admits the scopes its token carries. Each person-only command runs on a
// token carrying every scope, and one of its requests must be admitted by
// none. So this fails on a route or body the declared scopes miss, a declared
// scope none of a command's runs needs, a person-only command some scope now
// reaches, a command reaching the API that declares nothing, a declaring
// command with no run below, and a scope the CLI lists that the API does not.
func TestService_EachCommandSendsOnlyRoutesItsOwnScopesReach(t *testing.T) {
	if listed := slices.Sorted(maps.Keys(apiScopeTable(t))); !slices.Equal(listed, slices.Sorted(slices.Values(serviceScopes))) {
		t.Errorf("the CLI knows the scopes %v, and the API lists %v", serviceScopes, listed)
	}
	gate := apiScopeGate(t)
	idp := serviceIDP(t)

	openIssue := `{"id":"019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b","number":412,"title":"t","status":"open"}`
	// A write that checks the issue before it sends reads it as its resource, cut to what it checks.
	openResource := issueResource(`{"title":"t"}`, `{"state":"open"}`)
	incomingResource := issueResource(`{"title":"t"}`, `{"state":"incoming"}`)
	heldClaim := `{"claim":{"id":1,"record_number":412,"holder":"` + serviceClientID + `","started_ts":"2026-10-19T00:00:00Z",` +
		`"expires_ts":"2026-10-20T00:00:00Z","state":"live","record":{"number":412,"kind":"issue","title":"t","status":"open"}},` +
		`"side_effects":[],"warnings":[]}`
	worklog := `{"name":"412.1","record_number":412,"sequence":1,"record":{"number":412,"kind":"issue","title":"t","status":"open"},` +
		`"opened_by":"` + serviceClientID + `","started_ts":"2026-10-19T00:00:00Z","state":"live","stage":"started"}`
	wroteWorklog := `{"worklog":` + worklog + `,"side_effects":[],"warnings":[]}`
	const fixtureSession = "0f6e2a4c-1b3d-4e5f-8a9b-0c1d2e3f4a5b"
	agentSession := `{"id":"` + fixtureSession + `","first_seen_ts":"2026-11-02T10:00:00Z","message_count":5,"amounts":{},"amounts_outside_worklogs":null,"spans":[]}`
	reportedSession := `{"session":` + agentSession + `,"side_effects":[],"warnings":[]}`
	pursuit := `{"number":2950,"name":"Data Warehouse","status":"active","ideas":[],"initiatives":[]}`
	plan := filepath.Join(t.TempDir(), "plan.md")
	if err := os.WriteFile(plan, []byte("# Plan\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	weightsFile := filepath.Join("testdata", "weights", "slate-weights.yaml")
	costRatesFile := filepath.Join("testdata", "cost-rates", "measured-30-days-to-2026-12-30.json")
	judged := func(number int) string {
		return fmt.Sprintf(`{"number":%d,"benefit_per_week":2,"benefit_reason":"r","side_effects":[],"warnings":[]}`, number)
	}
	// An edit reads its line and checks from the written resource, cut to what it prints.
	edited := func(number int, spec string) string {
		return fmt.Sprintf(`{"resource":{"metadata":{"identifiers":{"slate-record":%d}},"spec":%s},"side_effects":[],"warnings":[]}`, number, spec)
	}
	const benefit = "--benefit-per-week=2"
	const reason = "--benefit-reason=Every sync after it starts clean"
	calls := []struct {
		args []string
		body string
		// byPath answers a call that makes a second request of another shape.
		byPath map[string]string
	}{
		{[]string{"search", "sync", "--json"}, `[]`, nil},
		{[]string{"issues", "list", "--json"}, `[]`, nil},
		{[]string{"issues", "list", "--blocked", "--json"}, `[]`, nil},
		{[]string{"next", "--step", "build", "--json"}, `{"queue":[],"claimed":[]}`, nil},
		{
			[]string{"show", "412", "--json", "--changes", "5"},
			`{"kind":"idea","number":412,"record":{}}`,
			map[string]string{"/api/v1/records/412/changes": `[]`},
		},
		{
			[]string{"show", "412", "413", "--json"},
			`{"items":[{"metadata":{"identifiers":{"slate-record":412}}},{"metadata":{"identifiers":{"slate-record":413}}}],"missing":[],"failed":[]}`,
			nil,
		},
		{[]string{"issues", "show", "412", "413", "--json"}, `{}`, nil},
		{[]string{"issues", "show", "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b", "--json"}, `{}`, nil},
		{[]string{"dependencies", "tree", "--json"}, `[]`, nil},
		{[]string{"initiatives", "list", "--json"}, `[]`, nil},
		{
			[]string{"initiatives", "show", "Practical help guides", "--json"},
			`[]`,
			map[string]string{"/api/v1/initiatives/Practical help guides": `{}`},
		},
		{[]string{"initiatives", "progress", "Practical help guides", "--json"}, `[]`, nil},
		{[]string{"initiatives", "board", "--json"}, `{}`, nil},
		{[]string{"initiatives", "steps", "Practical help guides", "--json"}, `{}`, nil},
		{[]string{"initiatives", "scenarios", "Practical help guides", "--json"}, `{}`, nil},
		{[]string{"initiatives", "shared-paths", "--pursuit", "Data Warehouse", "--json"}, `{}`, nil},
		{[]string{"issues", "steps", "412", "--json"}, `{}`, nil},
		{[]string{"forecast", "--by", "initiative", "--json"}, `{}`, nil},
		{
			[]string{"tui", "--json"},
			`{}`,
			map[string]string{
				"/api/v1/initiatives/board":    `{"bands":[{"band":"week","initiative_count":1}],"initiatives":[{"number":412,"effective_band":"week"}]}`,
				"/api/v1/initiatives/progress": `[]`,
			},
		},
		{[]string{"ideas", "list", "--json"}, `[]`, nil},
		{[]string{"ideas", "show", "412", "--json"}, `{}`, nil},
		{[]string{"documents", "list", "412", "--json"}, `[]`, nil},
		{[]string{"documents", "show", "412", "plan", "--json"}, `{}`, nil},
		{[]string{"artifacts", "list", "6649", "--with-issues", "--json"}, `[]`, nil},
		{[]string{"artifacts", "show", "6649", "home-page", "--json"}, `{}`, nil},
		{
			[]string{"artifacts", "get", "6649", "home-page", "--out", filepath.Join(t.TempDir(), "home.png")},
			`PNG`,
			map[string]string{"/api/v1/artifacts/6649/home-page": `{"address":"6649/home-page","versions":[{"version":2}]}`},
		},
		{[]string{"artifacts", "open", "6649", "--with-issues"}, `[]`, nil},
		{[]string{"comments", "list", "412", "--json"}, `[]`, nil},
		{[]string{"checks", "list", "412", "--json"}, `[]`, nil},
		{[]string{"checks", "due", "-n", "20", "--json"}, `[]`, nil},
		{[]string{"checks", "request", "412", "--reason", "Its paths moved"}, `{"number":412,"check_request":null}`, nil},
		{[]string{"checks", "withdraw", "412"}, `{"number":412,"check_request":null}`, nil},
		{
			[]string{"checks", "add", "412", "--verdict", "duplicate", "--evidence", "Filed again as 411", "--cite", "issue:411"},
			`{"check":{"id":1,"record_number":412,"verdict":"duplicate"},"side_effects":[],"warnings":[]}`,
			nil,
		},
		{[]string{"vocabulary", "--json"}, `{}`, nil},
		{[]string{"totals", "412", "--json"}, `{}`, nil},
		{[]string{"claims", "list", "--holder", serviceClientID, "--json"}, `[]`, nil},
		{[]string{"claims", "hold", "412", "--minutes", "2880"}, heldClaim, nil},
		{[]string{"claims", "hold", "--next"}, heldClaim, nil},
		{
			[]string{"claims", "hold", "--next", "--tag", "security"},
			heldClaim,
			map[string]string{"/api/v1/issues/412": issueResource(`{}`, `{"effective_tags":["security"]}`)},
		},
		{[]string{"claims", "extend", "412"}, heldClaim, nil},
		{[]string{"claims", "wait", "412", "--on", "the review round", "--kind", "review"}, heldClaim, nil},
		{[]string{"claims", "resume", "412"}, heldClaim, nil},
		{[]string{"claims", "advance", "412", "--step", "build"}, heldClaim, nil},
		{[]string{"claims", "release", "412"}, `{"claim":null,"side_effects":[],"warnings":[]}`, nil},
		{[]string{"worklogs", "list", "--record", "412", "--json"}, `[]`, nil},
		{[]string{"worklogs", "show", "412.1", "--json"}, worklog, nil},
		{[]string{"worklogs", "current", "--session", "run-pod-session"}, worklog, nil},
		{[]string{"worklogs", "start", "412", "--session", "run-pod-session"}, wroteWorklog, nil},
		{[]string{"worklogs", "join", "412.1", "--session", "run-pod-session"}, wroteWorklog, nil},
		{[]string{"worklogs", "link", "412.1", "--pr", "https://github.com/example/repo/pull/3"}, wroteWorklog, nil},
		{
			[]string{"worklogs", "link", "--session", "run-pod-session", "--commit", "4fca8f1"},
			wroteWorklog,
			map[string]string{"/api/v1/worklogs/current": worklog},
		},
		{[]string{"worklogs", "edit", "412.1", "--step", "preflight"}, wroteWorklog, nil},
		{[]string{"worklogs", "finish", "412.1"}, wroteWorklog, nil},
		{[]string{"sessions", "show", fixtureSession, "--json"}, agentSession, nil},
		{[]string{"sessions", "report", fixtureSession, "--file", "testdata/sessions/amounts-report.json"}, reportedSession, nil},
		{[]string{"comments", "add", "412", "--body-file", plan}, `{"comment":{"id":1,"record_number":412}}`, nil},
		{[]string{"documents", "write", "412", "plan", "--file", plan}, `{}`, nil},
		{[]string{"artifacts", "write", "6649", "home-page", "--file", plan}, `{}`, nil},
		{[]string{"issues", "complete", "412"}, openResource, nil},
		{[]string{"issues", "accept", "412"}, incomingResource, nil},
		{[]string{"issues", "cancel", "412", "--duplicate-of", "411"}, openResource, nil},
		{[]string{"issues", "edit", "412", "--title", "the exporter gives up", "--description", "It gives up after one retry"}, openIssue, nil},
		{[]string{"issues", "edit", "412", "--initiative", "Practical help guides"}, openIssue, nil},
		{
			[]string{"issues", "edit", "412", "--acceptance", "It answers 200", "--path", "src/slate"},
			openIssue,
			map[string]string{"/api/v1/issues/412": issueResource(`{"footprint":[{"repo":"slate","paths":[],"joined_by":"declared","is_declared":true,"joined_ts":"2026-01-01T00:00:00Z"}]}`, `{"state":"open"}`)},
		},
		{[]string{"issues", "edit", "412", "--tag", "security"}, edited(412, `{"tags":["security"]}`), nil},
		{
			[]string{"issues", "edit", "412", benefit, reason},
			openResource,
			map[string]string{"/api/v1/records/412/benefit": judged(412)},
		},
		{
			[]string{"issues", "edit", "412", "--acceptance", "It answers 200", benefit, reason},
			edited(412, `{"title":"t"}`),
			map[string]string{"/api/v1/records/412/benefit": judged(412)},
		},
		{[]string{"weights", "show", "--json"}, `{}`, nil},
		{[]string{"weights", "list", "--json"}, `[]`, nil},
		{[]string{"weights", "set", "--file", weightsFile}, `{"weights":{"id":1,"unit":"input-token-equivalents"}}`, nil},
		{[]string{"cost-rates", "show", "--json"}, `{"rates":[]}`, nil},
		{[]string{"cost-rates", "set", "--file", costRatesFile}, `{"cost_rates":{"rates":[]},"side_effects":[],"warnings":[]}`, nil},
		{[]string{"estimate-params", "show", "--json"}, `{"nearest":20}`, nil},
		{[]string{"estimate-params", "list", "--json"}, `[]`, nil},
		{[]string{"tags", "list", "--json"}, `[]`, nil},
		{[]string{"labels", "list", "--json"}, `[]`, nil},
		{[]string{"labels", "show", "area-api", "--json"}, `{"slug":"area-api"}`, nil},
		{[]string{"pursuits", "list", "--json"}, `[]`, nil},
		{
			[]string{"pursuits", "show", "Data Warehouse", "--json"},
			pursuit,
			map[string]string{"/api/v1/records/2950/changes": `[]`},
		},
		{[]string{"pursuits", "roadmap", "show", "Data Warehouse", "--json"}, `{"pursuit":2950,"version":0,"current_phase":null,"phases":[]}`, nil},
		{[]string{"focus", "show", "--json"}, `{}`, nil},
		{[]string{"focus", "list", "--json"}, `[]`, nil},
		{[]string{"focus", "usage", "--focus", "3", "--json"}, `{}`, nil},
		{
			[]string{"focus", "set", "--statement", "Warehouse first", "--until", "2099-12-31", "--share", "Data Warehouse=0.6", "--share", "3010=0.2"},
			`{}`,
			map[string]string{"/api/v1/pursuits/Data Warehouse": pursuit},
		},
		{[]string{"focus", "end", "--reason", "The audit finished early"}, `{}`, nil},
		{[]string{"upkeep", "pending", "--json"}, `{}`, nil},
		{[]string{"upkeep", "run", "--json"}, `{"brief":{}}`, nil},
		{[]string{"upkeep", "list", "--json"}, `[]`, nil},
		{[]string{"upkeep", "show", "12", "--json"}, `{}`, nil},
		{[]string{"upkeep", "show", "12", "--brief", "--json"}, `{}`, nil},
		{[]string{"upkeep", "leave", "12", "31", "--note", "they fix different bugs"}, `{"left":[]}`, nil},
		{[]string{"upkeep", "renew", "12"}, `{}`, nil},
		{[]string{"upkeep", "finish", "12", "--json"}, `{}`, nil},
		{[]string{"initiatives", "fold", "31", "--into", "24"}, `{"initiative":{"number":24,"name":"Score the turn ends"}}`, nil},
		{[]string{"dependencies", "add", "412", "--depends-on", "411"}, openIssue, nil},
		{[]string{"dependencies", "remove", "412", "--depends-on", "411"}, openIssue, nil},
		{[]string{"issues", "reorder", "412", "--after", "398"}, openIssue, nil},
		{
			[]string{"ideas", "create", "--title", "Run review rounds on a schedule", "--ref", "capture/01a1b689"},
			`{"idea":{"number":1860,"title":"t","refs":[{"ref":"capture/01a1b689","kind":"key"}]}}`,
			nil,
		},
		{
			[]string{"ideas", "create", "--title", "Run review rounds on a schedule", "--pursuit", "Data Warehouse"},
			`{"idea":{"number":1860,"title":"t","pursuits":[{"number":2950,"name":"Data Warehouse"}]}}`,
			map[string]string{"/api/v1/pursuits/Data Warehouse": pursuit},
		},
		{[]string{"ideas", "link", "1860", "capture/01a1b689"}, `{}`, nil},
		{[]string{"issues", "link", "412", "capture/01a1b689"}, `{}`, nil},
		{[]string{"initiatives", "link", "Practical help guides", "capture/01a1b689"}, `{}`, nil},
		{
			[]string{"issues", "create", "--title", "Left of the guides", "--initiative", "Practical help guides", "--status", "incoming", "--session", "run-pod-session"},
			`{}`,
			map[string]string{
				"/api/v1/initiatives":      `[{"id":"019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5c","name":"Practical help guides"}]`,
				"/api/v1/worklogs/current": worklog,
			},
		},
		{
			[]string{"issues", "create", "--title", "Undo drops the last edit", "--status", "incoming", "--session", "", "--pin-for", "chris", "--pin-via", "capture/01a1b689"},
			`{}`,
			nil,
		},
		{
			[]string{"issues", "create", "--title", "Retry the upload once", "--status", "incoming", "--session", "", "--hold", "--step", "build"},
			`{"issue":` + openIssue + `}`,
			map[string]string{"/api/v1/claims": heldClaim},
		},
		{[]string{"initiatives", "create", "--name", "Practical help guides", "--summary", "A person finds the guide they need"}, `{}`, nil},
		{[]string{"initiatives", "edit", "Practical help guides", "--summary", "A person finds the guide they need"}, `{}`, nil},
		{
			[]string{"initiatives", "edit", "Practical help guides", "--pursuit", "Data Warehouse"},
			edited(398, `{"pursuits":[{"number":2950,"name":"Data Warehouse"}]}`),
			map[string]string{"/api/v1/pursuits/Data Warehouse": pursuit},
		},
		{
			[]string{"initiatives", "edit", "Practical help guides", benefit, reason},
			`{"metadata":{"identifiers":{"slate-record":398}}}`,
			map[string]string{"/api/v1/records/398/benefit": judged(398)},
		},
		{
			[]string{"initiatives", "edit", "398", "--summary", "A person finds the guide they need", benefit, reason},
			edited(398, `{"title":"Practical help guides"}`),
			map[string]string{"/api/v1/records/398/benefit": judged(398)},
		},
		{
			[]string{"ideas", "edit", "1860", benefit, reason},
			`{"metadata":{"identifiers":{"slate-record":1860}}}`,
			map[string]string{"/api/v1/records/1860/benefit": judged(1860)},
		},
		{
			[]string{"ideas", "edit", "1860", "--pursuit", "Data Warehouse"},
			edited(1860, `{"title":"t","pursuits":[{"number":2950,"name":"Data Warehouse"}]}`),
			map[string]string{"/api/v1/pursuits/Data Warehouse": pursuit},
		},
		{
			[]string{"ideas", "edit", "1860", "--pursuit", "2950", benefit, reason},
			edited(1860, `{"title":"t","pursuits":[{"number":2950,"name":"Data Warehouse"}]}`),
			map[string]string{"/api/v1/records/1860/benefit": judged(1860)},
		},
		{
			[]string{"ideas", "size", "1860", "--issues", "2", "--reason", "A store and the CLI that reads it"},
			`{"idea":{"number":1860,"title":"t"},"side_effects":[],"warnings":[]}`,
			nil,
		},
		{[]string{"upkeep", "run", "--unscored", "5", "--json"}, `{"brief":{}}`, nil},
		{[]string{"initiatives", "complete", "Practical help guides"}, `{}`, nil},
		{[]string{"initiatives", "drop", "Practical help guides", "--reason", "Merged into the help initiative"}, `{}`, nil},
		{[]string{"initiatives", "shelve", "Practical help guides"}, `{}`, nil},
		{[]string{"initiatives", "reopen", "Practical help guides"}, `{}`, nil},
		{[]string{"changes", "export", "3.81244/records/412", "--json"}, `{"sent":["3.81244/records/412"],"unknown":[]}`, nil},
	}
	runs := make([]serviceRun, 0, len(calls))
	for _, call := range calls {
		runs = append(runs, serviceRun{args: call.args, body: call.body, byPath: call.byPath})
	}
	runs = append(runs, forestVerbRuns(heldClaim, worklog, wroteWorklog)...)

	var (
		mu sync.Mutex
		// used is each command's scopes that reached a request one of its runs sent.
		used = map[string]map[string]bool{}
		// admittedUnder is, for each command, whether a scope admits every request its runs sent.
		admittedUnder = map[string][]func(scope string) bool{}
	)
	for _, call := range runs {
		command, _, err := NewRootCommand().Find(call.args)
		if err != nil {
			t.Fatalf("%v names no command: %v", call.args, err)
		}
		path := command.CommandPath()
		t.Run(strings.Join(call.args, " "), func(t *testing.T) {
			if call.setup != nil {
				call.setup(t)
			}
			var sent int
			// carried is the scopes this run's token carries, and needed the
			// ones among them that admitted one of its requests.
			var carried []string
			needed := map[string]bool{}
			api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				sent++
				request, raw, fields := sentRequest(r)
				var reached bool
				scopes := tokenScopes(r.Header.Get("Authorization"))
				mu.Lock()
				carried = scopes
				admittedUnder[path] = append(admittedUnder[path], func(scope string) bool {
					return gate.admits(scope, request, fields, servedStatus(call.body))
				})
				mu.Unlock()
				for _, scope := range scopes {
					if gate.admits(scope, request, fields, servedStatus(call.body)) {
						reached = true
						mu.Lock()
						needed[scope] = true
						if used[path] == nil {
							used[path] = map[string]bool{}
						}
						used[path][scope] = true
						mu.Unlock()
					}
				}
				if !reached {
					t.Errorf("sent %s %s on a token for %v, which the API admits under none of them", request, raw, tokenScopes(r.Header.Get("Authorization")))
				}
				// The API refuses a scoped client any actor on a claim,
				// worklog or ref write but its own id. A join names a session alone.
				signed := strings.HasPrefix(r.URL.Path, "/api/v1/claims") || strings.HasPrefix(r.URL.Path, "/api/v1/worklogs") ||
					strings.HasSuffix(r.URL.Path, "/refs")
				if r.Method == http.MethodPost && signed && !strings.HasSuffix(r.URL.Path, "/join") {
					var write struct {
						Holder     string `json:"holder"`
						ReleasedBy string `json:"released_by"`
						OpenedBy   string `json:"opened_by"`
						LinkedBy   string `json:"linked_by"`
						FinishedBy string `json:"finished_by"`
					}
					err := json.Unmarshal(raw, &write)
					if named := write.Holder + write.ReleasedBy + write.OpenedBy + write.LinkedBy + write.FinishedBy; err != nil || named != serviceClientID {
						t.Errorf("a service wrote %s as %q (%v), want its client id %s", r.URL.Path, named, err, serviceClientID)
					}
				}
				answerAsAsked(w, r)
				body, ok := call.byPath[r.URL.Path]
				if !ok {
					body = call.body
				}
				_, _ = w.Write([]byte(cutAsAsked(r, body)))
			}))
			t.Cleanup(api.Close)
			asService(t, idp.URL, api.URL, serviceSecret)
			if _, err := runService(t, call.args...); err != nil {
				t.Fatalf("run as a service: %v", err)
			}
			if sent == 0 {
				t.Fatal("sent nothing to hold against the scopes")
			}
			// A client registered for only what this run sends would be refused
			// a grant naming more, as Authelia refuses a whole request.
			for _, scope := range carried {
				if !needed[scope] {
					t.Errorf("asked the grant for %s, which none of the requests this run sent needs", scope)
				}
			}
		})
	}

	completedResource := issueResource(`{"title":"t"}`, `{"state":"completed"}`)
	idea := `{"id":"019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5d","number":1860,"title":"t","status":"open"}`
	ideaResource := `{"metadata":{"identifiers":{"slate-record":1860}},"spec":{"title":"t"},"status":{"state":"open"}}`
	roadmapFile := filepath.Join(t.TempDir(), "roadmap.yaml")
	if err := os.WriteFile(roadmapFile, []byte("phases:\n  - ends_when: the events land\n    records: [2653]\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	personOnlyCalls := []struct {
		args []string
		body string
	}{
		{[]string{"labels", "create", "area-db", "--group", "area"}, `{}`},
		{[]string{"labels", "edit", "area-db", "--group", "area"}, `{}`},
		{[]string{"labels", "delete", "area-db", "--yes"}, `{}`},
		{[]string{"tags", "create", "security", "--description", "What an attacker reaches"}, `{}`},
		{[]string{"tags", "edit", "security", "--description", "Credentials and roles"}, `{}`},
		{[]string{"tags", "rename", "perf", "performance"}, `{}`},
		{[]string{"tags", "delete", "perf", "--yes"}, `{}`},
		{[]string{"pursuits", "create", "--name", "Data Warehouse", "--summary", "All data flows through the warehouse"}, `{}`},
		{[]string{"pursuits", "edit", "Data Warehouse", "--summary", "Every tool reads the warehouse"}, `{}`},
		{[]string{"pursuits", "shelve", "Data Warehouse"}, `{}`},
		{[]string{"pursuits", "reopen", "Data Warehouse"}, `{}`},
		{[]string{"pursuits", "complete", "Data Warehouse"}, `{}`},
		{[]string{"pursuits", "drop", "Data Warehouse", "--reason", "Folded into another"}, `{}`},
		{[]string{"pursuits", "roadmap", "set", "Data Warehouse", "--file", roadmapFile, "--version", "0"}, `{}`},
		{[]string{"ideas", "edit", "1860", "--title", "Run review rounds weekly"}, idea},
		{[]string{"ideas", "promote", "1860", "--summary", "Review rounds run on a schedule"}, idea},
		{[]string{"ideas", "fold", "1860", "--into", "1501"}, ideaResource},
		{[]string{"upkeep", "undo", "12"}, `{}`},
		{[]string{"estimate-params", "fit"}, `{}`},
		{[]string{"comments", "remove", "57", "--yes"}, `{}`},
		{[]string{"claims", "adopt", "412", "--from", "dead-session"}, `{}`},
		{[]string{"issues", "delete", "412", "--yes"}, openIssue},
		{[]string{"issues", "pin", "412"}, openIssue},
		{[]string{"issues", "unpin", "412"}, openIssue},
		{[]string{"initiatives", "pin", "Practical help guides"}, `{}`},
		{[]string{"initiatives", "unpin", "Practical help guides"}, `{}`},
		{[]string{"initiatives", "step-outcome", "Practical help guides", "--step", "design", "--accepted", "3", "--changed", "1", "--rejected", "2"}, `{}`},
		{[]string{"ideas", "pin", "1860"}, idea},
		{[]string{"ideas", "unpin", "1860"}, idea},
		{[]string{"ideas", "delete", "1860", "--yes"}, idea},
		{[]string{"issues", "reopen", "412"}, completedResource},
		{[]string{"initiatives", "delete", "Practical help guides", "--yes"}, `{"id":"019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5c","name":"Practical help guides"}`},
	}
	ranAsPerson := map[string]bool{}
	for _, call := range personOnlyCalls {
		command, _, err := NewRootCommand().Find(call.args)
		if err != nil {
			t.Fatalf("%v names no command: %v", call.args, err)
		}
		path := command.CommandPath()
		ranAsPerson[path] = true
		t.Run(strings.Join(call.args, " "), func(t *testing.T) {
			var sent, refused []string
			api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				request, raw, fields := sentRequest(r)
				sent = append(sent, request+" "+string(raw))
				admitted := func(scope string) bool { return gate.admits(scope, request, fields, servedStatus(call.body)) }
				if !slices.ContainsFunc(serviceScopes, admitted) {
					refused = append(refused, request)
					w.Header().Set("Content-Type", "application/json")
					w.WriteHeader(http.StatusForbidden)
					_, _ = w.Write([]byte(`{"message":"no scope reaches this"}`))
					return
				}
				answerAsAsked(w, r)
				_, _ = w.Write([]byte(call.body))
			}))
			t.Cleanup(api.Close)
			handToken(t, api.URL, tokenFor(serviceScopes))
			_, err := runService(t, call.args...)
			if len(refused) == 0 {
				t.Errorf("%s declares personOnly(), and a client holding every scope is admitted all it sent: %v (%v)", path, sent, err)
			}
		})
	}

	// auth and config take --api to say which deployment they mean, and ask a
	// grant of their own or none.
	var walk func(*cobra.Command)
	walk = func(cmd *cobra.Command) {
		if cmd.Name() == "auth" || cmd.Name() == "config" {
			return
		}
		for _, child := range cmd.Commands() {
			walk(child)
		}
		if cmd.HasSubCommands() || cmd.Flag("api") == nil {
			return
		}
		grant, declared := declaredGrant(cmd)
		switch {
		case !declared:
			t.Errorf("%s reaches the API and declares no service scopes", cmd.CommandPath())
		case grant.held:
		case len(grant.scopes) == 0:
			if !ranAsPerson[cmd.CommandPath()] {
				t.Errorf("%s declares personOnly(), and no run above holds it against the routes", cmd.CommandPath())
			}
		case used[cmd.CommandPath()] == nil:
			t.Errorf("%s declares %v, and no run above holds them against its routes", cmd.CommandPath(), grant.scopes)
		default:
			for _, scope := range grant.scopes {
				if !used[cmd.CommandPath()][scope] {
					t.Errorf("%s declares %s, which no route its runs above sent needs", cmd.CommandPath(), scope)
				}
			}
			// A grant falls back to each of these alone, so each must admit every request on its own.
			for _, scope := range grant.orElse {
				for _, admits := range admittedUnder[cmd.CommandPath()] {
					if !admits(scope) {
						t.Errorf("%s declares %s as enough alone, and a request its runs above sent passes no gate under it", cmd.CommandPath(), scope)
					}
				}
			}
		}
	}
	walk(NewRootCommand())
}

func TestHandedToken_SearchCarriesTheTokenTheCommandHands(t *testing.T) {
	var authorization string
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		authorization = r.Header.Get("Authorization")
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`[]`))
	}))
	t.Cleanup(api.Close)
	handToken(t, api.URL, "handed-access-token")

	if _, err := runService(t, "search", "sync"); err != nil {
		t.Fatalf("search on a handed token: %v", err)
	}
	if authorization != "Bearer handed-access-token" {
		t.Errorf("the API saw Authorization %q, want the handed token", authorization)
	}
	t.Setenv(config.ClientSecretEnv, serviceSecret)
	if _, err := runService(t, "search", "sync"); err == nil || !strings.Contains(err.Error(), "two credentials") {
		t.Errorf("a token_command beside %s: err = %v", config.ClientSecretEnv, err)
	}
}

func TestService_AnyOneScopeGrantKeepsTheFirstScopeTheClientHolds(t *testing.T) {
	var carried []string
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		carried = tokenScopes(r.Header.Get("Authorization"))
		answerAsAsked(w, r)
		_, _ = w.Write([]byte(`{"comment":{"id":1,"record_number":412}}`))
	}))
	t.Cleanup(api.Close)

	worker := scopedIDP(t, provider{held: []string{scopeClaimedRecordCommentsWrite}})
	asService(t, worker.URL, api.URL, serviceSecret)
	if _, err := runService(t, "comments", "add", "412", "Opened pull request 12"); err != nil {
		t.Fatalf("comments add on a client holding only the claimed-record scope: %v", err)
	}
	if !slices.Equal(carried, []string{scopeClaimedRecordCommentsWrite}) {
		t.Errorf("the token carried %v, want only %s", carried, scopeClaimedRecordCommentsWrite)
	}

	reader := scopedIDP(t, provider{held: []string{scopeRecordsRead}})
	asService(t, reader.URL, api.URL, serviceSecret)
	_, err := runService(t, "comments", "add", "412", "Opened pull request 12")
	if exitCodeFor(err) != statusCredentialRefused || !strings.Contains(err.Error(), scopeCommentsWrite+" "+scopeClaimedRecordCommentsWrite) {
		t.Errorf("a client holding neither: exit %d, %v, want %d naming both scopes", exitCodeFor(err), err, statusCredentialRefused)
	}
}

func TestHandedToken_AClaimedRecordRefusalPrintsItsCodeAndBlamesNoToken(t *testing.T) {
	const refused = "A claimed-record scope writes only on a record whose live claim the write's session holds, so not on #412: " +
		"session resubmitted holds no live claim on it. slate-svc-fleet-runs holds its live claim in session first."
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusForbidden)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"error": "Forbidden", "message": refused, "code": "claimed_record_required", "record": 412, "session": "resubmitted",
		})
	}))
	t.Cleanup(api.Close)
	handToken(t, api.URL, "handed-access-token")

	_, err := runService(t, "comments", "add", "412", "Opened pull request 12", "--session", "resubmitted")
	if err == nil || err.Error() != "claimed_record_required: "+refused {
		t.Fatalf("got %v, want the code before the API's sentence", err)
	}
	if strings.Contains(err.Error(), "handed") || exitCodeFor(err) != 1 {
		t.Errorf("exit %d, %v: a refusal of the record blames no token and exits 1", exitCodeFor(err), err)
	}
}

func TestService_CommentsAddWhileTheProviderDropsItsConnectionsSendsNothingAndExitsNoAnswer(t *testing.T) {
	var sent int
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		sent++
		w.WriteHeader(http.StatusCreated)
	}))
	t.Cleanup(api.Close)
	// The provider accepts each connection and drops it unanswered.
	idp := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		conn, _, err := http.NewResponseController(w).Hijack()
		if err == nil {
			_ = conn.Close()
		}
	}))
	t.Cleanup(idp.Close)
	asService(t, idp.URL, api.URL, serviceSecret)

	_, err := runService(t, "comments", "add", "412", "Opened pull request 12")
	if exitCodeFor(err) != statusNoAnswer || sent != 0 || strings.Contains(err.Error(), "POST") {
		t.Errorf("exit %d, %d requests, %v: want %d, none sent, and no word of a POST whose answer was lost", exitCodeFor(err), sent, err, statusNoAnswer)
	}
}
