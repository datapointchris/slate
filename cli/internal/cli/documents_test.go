package cli

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/datapointchris/slate/cli/internal/api"
)

func TestComments_AddSendsTheTextAfterTheRecordAndTheSessionWritingIt(t *testing.T) {
	var sent api.CommentAddInput
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&sent)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"comment":{"id":7,"record_number":412,"worklog":"412.2"}}`))
	}))
	t.Cleanup(server.Close)
	asService(t, serviceIDP(t).URL, server.URL, serviceSecret)
	t.Setenv(claudeCodeSessionEnv, "s1")

	out, err := runService(t, "comments", "add", "412", "--document", "plan", "--line", "2", "Split this step")
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	if sent.Body != "Split this step" || strValue(sent.Session) != "s1" || strValue(sent.Document) != "plan" || sent.Line == nil || *sent.Line != 2 {
		t.Errorf("sent %+v, want the text after the record on plan line 2 from session s1", sent)
	}
	if !strings.Contains(out, "in worklog 412.2") {
		t.Errorf("printed %q, want the worklog the comment names", out)
	}
}

// `slate documents list -n 1` gets one row of three records. The row cap cut
// them, so the note naming --records would advise a flag that shows no more.
func TestDocumentsList_RecordsSendsTheBoundAndSaysOnStderrHowManyRecordsWentUnshownUnlessARowCapCutThem(t *testing.T) {
	var query string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		query = r.URL.RawQuery
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("X-Total-Records", "3")
		_, _ = w.Write([]byte(`[{"record_number":412,"name":"plan","address":"412/plan","kind":"plan","latest":{"version":1},` +
			`"comment_count":0,"record":{"number":412,"kind":"issue","title":"Retry the upload","status":"open"}}]`))
	}))
	t.Cleanup(server.Close)
	asService(t, serviceIDP(t).URL, server.URL, serviceSecret)

	for _, run := range []struct {
		args        []string
		query, note string
	}{
		{[]string{"documents", "list", "--records", "1"}, "record_limit=1", "1 of 3 records shown: --records 3 shows the rest"},
		{[]string{"documents", "list", "--records", "1", "--json"}, "record_limit=1", "1 of 3 records shown: --records 3 shows the rest"},
		{[]string{"documents", "list", "-n", "1"}, "limit=1", ""},
	} {
		args := run.args
		root := NewRootCommand()
		var out, errs bytes.Buffer
		root.SetOut(&out)
		root.SetErr(&errs)
		root.SetArgs(args)
		if err := root.Execute(); err != nil {
			t.Fatalf("%v: %v", args, err)
		}
		if query != run.query {
			t.Errorf("%v sent %q, want %s", args, query, run.query)
		}
		if strings.TrimSpace(errs.String()) != run.note {
			t.Errorf("%v stderr = %q, want %q", args, errs.String(), run.note)
		}
		if args[len(args)-1] == "--json" {
			var rows []map[string]json.RawMessage
			if err := json.Unmarshal(out.Bytes(), &rows); err != nil || len(rows) != 1 || rows[0]["record"] == nil {
				t.Errorf("--json printed %s (%v), want a bare array naming each document's record", out.String(), err)
			}
		}
	}
}

func TestDocumentsShow_PrintsALineCommentUnderItsLineAndOneWhoseLineChangedAfter(t *testing.T) {
	two, now := 2, time.Date(2026, 11, 2, 9, 0, 0, 0, time.UTC)
	comment := func(id int, line int, text string, shown *int) api.PlacedComment {
		return api.PlacedComment{
			ID: id, RecordNumber: 412, Body: "comment " + text, WrittenTS: now, On: &api.CommentLine{Document: "plan", Version: 1, Line: line, Text: text},
			ShownLine: shown,
		}
	}
	document := api.Document{
		Record:  api.RecordSummary{Number: 412, Title: "Retry the upload"},
		Address: "412/plan",
		Kind:    "plan",
		Version: api.DocumentVersion{
			Version: 2, WrittenBy: "s", WrittenTS: now, LineCount: 3,
			Body:  "a\nb\nc moved\n",
			Lines: []string{"a", "b", "c moved"},
		},
		Versions: []api.DocumentVersionSummary{{Version: 1}, {Version: 2}},
		Comments: []api.PlacedComment{comment(1, 2, "b", &two), comment(2, 3, "c", nil)},
	}
	var out bytes.Buffer
	printDocument(&out, document, now)

	printed := out.String()
	under := strings.Index(printed, "comment b")
	if line2, line3 := strings.Index(printed, "  2  b"), strings.Index(printed, "  3  c moved"); line2 < 0 || under < line2 || under > line3 {
		t.Errorf("want the comment on b printed between lines 2 and 3:\n%s", printed)
	}
	if changed := strings.Index(printed, "Comments on lines not in version 2 (1)"); changed < strings.Index(printed, "  3  c moved") ||
		!strings.Contains(printed[changed:], "it was on: c") {
		t.Errorf("want the comment on c after the document, quoting its line:\n%s", printed)
	}
}

// An API that predates fields ignores the key and answers 200, so only the
// answer shows whether the fields were stored.
func TestDocumentsWrite_FailsWhereTheVersionItGetsBackLacksTheFieldsItSent(t *testing.T) {
	dir := t.TempDir()
	plan, fields := dir+"/plan.md", dir+"/fields.json"
	for path, content := range map[string]string{plan: "# Plan\n", fields: `{"go": true, "built_on": {"design": 4}}`} {
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	var sent map[string]json.RawMessage
	var answer string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&sent)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"document":{"address":"412/plan","kind":"plan","version":{"version":2` + answer + `}},"side_effects":[],"warnings":[]}`))
	}))
	t.Cleanup(server.Close)
	asService(t, serviceIDP(t).URL, server.URL, serviceSecret)

	kept := `,"fields":{"built_on":{"design":4},"go":true}`
	// --fields is the hidden name that callers released before --fields-file still send.
	for _, run := range []struct{ flag, answer, refused string }{
		{"--fields-file", "", "slate's API predates document fields"},
		{"--fields-file", kept, ""},
		{"--fields", kept, ""},
	} {
		answer = run.answer
		_, err := runService(t, "documents", "write", "412", "plan", "--file", plan, run.flag, fields)
		if run.refused == "" && err != nil || run.refused != "" && (err == nil || !strings.Contains(err.Error(), run.refused)) {
			t.Errorf("%s answered with %q: the write returned %v, want %q", run.flag, run.answer, err, run.refused)
		}
		if string(sent["fields"]) != `{"go":true,"built_on":{"design":4}}` {
			t.Errorf("sent fields %s, want the file's object", sent["fields"])
		}
	}
}
