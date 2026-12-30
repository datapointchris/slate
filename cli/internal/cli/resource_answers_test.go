package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"sync/atomic"
	"testing"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// answerAsAsked sets the media type that the request asked for, and names the fields it selected,
// as the API answers on a route that serves a resource.
func answerAsAsked(w http.ResponseWriter, r *http.Request) {
	contentType := "application/json"
	if strings.HasPrefix(r.Header.Get("Accept"), transport.ResourceMediaType) {
		contentType = transport.ResourceMediaType
		if fields := r.URL.Query().Get("fields"); fields != "" {
			w.Header().Set(transport.FieldsHeader, fields)
		}
	}
	w.Header().Set("Content-Type", contentType)
}

// cutAsAsked is body cut as the API cuts a resource that answers r: where r reads the resource
// with fields, the keys every resource keeps and each path selected. Any other answer is body, so
// a read that names too few paths finds the rest missing, as it would on a real API.
func cutAsAsked(r *http.Request, body string) string {
	fields := r.URL.Query().Get("fields")
	if r.Method != http.MethodGet || fields == "" || !strings.HasPrefix(r.Header.Get("Accept"), transport.ResourceMediaType) {
		return body
	}
	return string(cutResourceBody([]byte(body), fields))
}

// cutResourceBody is resource cut to fields as the API cuts one: the keys every resource keeps,
// and each path selected. A body that is no JSON object comes back as it is.
func cutResourceBody(resource []byte, fields string) []byte {
	var whole map[string]any
	if json.Unmarshal(resource, &whole) != nil {
		return resource
	}
	kept := keyTree{"schema_version": nil, "kind": nil, "name": nil, "spec": keyTree{}, "status": keyTree{}}
	kept.add("metadata.identifiers")
	for _, path := range strings.Split(fields, ",") {
		kept.add(path)
	}
	cut, err := json.Marshal(kept.cut(whole))
	if err != nil {
		return resource
	}
	return cut
}

// issueResource is issue 412's resource as a cut read answers it: its number, and spec and status
// holding only the keys given.
func issueResource(spec, status string) string {
	return `{"metadata":{"identifiers":{"slate-record":412}},"spec":` + spec + `,"status":` + status + `}`
}

// recordedAnswers serves each route from the answer the API's suite wrote to
// resource-answers.json under the resource media type, as a real API answers it.
type recordedAnswers struct {
	slateclient.StrictServerInterface
	t       *testing.T
	answers map[string]json.RawMessage
}

// readRecordedAnswers keys each answer by its request, and each record read by its name.
func readRecordedAnswers(t *testing.T) recordedAnswers {
	t.Helper()
	raw, err := os.ReadFile("../../../tests/api/testdata/resource-answers.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Request string          `json:"request"`
		Body    json.RawMessage `json:"body"`
	}
	if err := json.Unmarshal(raw, &rows); err != nil {
		t.Fatal(err)
	}
	answers := map[string]json.RawMessage{}
	for _, row := range rows {
		key := row.Request
		if key == "GET /records/{number}" {
			var named struct{ Kind string }
			_ = json.Unmarshal(row.Body, &named)
			key += " " + named.Kind
		}
		answers[key] = row.Body
	}
	return recordedAnswers{t: t, answers: answers}
}

func recorded[T any](a recordedAnswers, key string) T {
	a.t.Helper()
	var value T
	if err := json.Unmarshal(a.answers[key], &value); err != nil {
		a.t.Fatalf("decode the recorded %s: %v", key, err)
	}
	return value
}

func (a recordedAnswers) RecordsReadOne(_ context.Context, r slateclient.RecordsReadOneRequestObject) (slateclient.RecordsReadOneResponseObject, error) {
	for _, kind := range []string{"idea", "initiative", "issue", "pursuit"} {
		key := "GET /records/{number} " + kind
		if recorded[struct{ Name string }](a, key).Name == "slate/records/"+r.Number {
			return slateclient.RecordsReadOne200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.RecordResource](a, key)}, nil
		}
	}
	a.t.Errorf("no recorded record is named slate/records/%s", r.Number)
	return nil, errors.New("no recorded record is named slate/records/" + r.Number)
}

func (a recordedAnswers) IssuesReadOne(context.Context, slateclient.IssuesReadOneRequestObject) (slateclient.IssuesReadOneResponseObject, error) {
	return slateclient.IssuesReadOne200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.IssueResource](a, "GET /issues/{id}")), nil
}

func (a recordedAnswers) IdeasReadOne(context.Context, slateclient.IdeasReadOneRequestObject) (slateclient.IdeasReadOneResponseObject, error) {
	return slateclient.IdeasReadOne200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.IdeaResource](a, "GET /records/{number} idea")), nil
}

func (a recordedAnswers) InitiativesReadOne(context.Context, slateclient.InitiativesReadOneRequestObject) (slateclient.InitiativesReadOneResponseObject, error) {
	return slateclient.InitiativesReadOne200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.InitiativeResource](a, "GET /records/{number} initiative")), nil
}

func (a recordedAnswers) PursuitsReadOne(context.Context, slateclient.PursuitsReadOneRequestObject) (slateclient.PursuitsReadOneResponseObject, error) {
	return slateclient.PursuitsReadOne200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.PursuitResource](a, "GET /records/{number} pursuit")), nil
}

func (a recordedAnswers) WorklogsReadOne(context.Context, slateclient.WorklogsReadOneRequestObject) (slateclient.WorklogsReadOneResponseObject, error) {
	return slateclient.WorklogsReadOne200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.WorklogResource](a, "GET /worklogs/{name}")}, nil
}

func (a recordedAnswers) WorklogsReadCurrent(context.Context, slateclient.WorklogsReadCurrentRequestObject) (slateclient.WorklogsReadCurrentResponseObject, error) {
	return slateclient.WorklogsReadCurrent200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.WorklogResource](a, "GET /worklogs/{name}")), nil
}

func (a recordedAnswers) IssuesReadMany(context.Context, slateclient.IssuesReadManyRequestObject) (slateclient.IssuesReadManyResponseObject, error) {
	return slateclient.IssuesReadMany200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.IssueResourceList](a, "GET /issues")}, nil
}

func (a recordedAnswers) IdeasReadMany(context.Context, slateclient.IdeasReadManyRequestObject) (slateclient.IdeasReadManyResponseObject, error) {
	return slateclient.IdeasReadMany200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.IdeaResourceList](a, "GET /ideas")), nil
}

func (a recordedAnswers) InitiativesReadMany(context.Context, slateclient.InitiativesReadManyRequestObject) (slateclient.InitiativesReadManyResponseObject, error) {
	return slateclient.InitiativesReadMany200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.InitiativeResourceList](a, "GET /initiatives")}, nil
}

func (a recordedAnswers) PursuitsReadMany(context.Context, slateclient.PursuitsReadManyRequestObject) (slateclient.PursuitsReadManyResponseObject, error) {
	return slateclient.PursuitsReadMany200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.PursuitResourceList](a, "GET /pursuits")), nil
}

func (a recordedAnswers) WorklogsReadMany(context.Context, slateclient.WorklogsReadManyRequestObject) (slateclient.WorklogsReadManyResponseObject, error) {
	return slateclient.WorklogsReadMany200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.WorklogResourceList](a, "GET /worklogs")}, nil
}

func (a recordedAnswers) RecordsReadMany(context.Context, slateclient.RecordsReadManyRequestObject) (slateclient.RecordsReadManyResponseObject, error) {
	return slateclient.RecordsReadMany200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.RecordResourceList](a, "GET /records")}, nil
}

func (a recordedAnswers) InitiativesReadProgress(context.Context, slateclient.InitiativesReadProgressRequestObject) (slateclient.InitiativesReadProgressResponseObject, error) {
	return slateclient.InitiativesReadProgress200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.InitiativeProgressResourceList](a, "GET /initiatives/progress")), nil
}

func (a recordedAnswers) QueueRead(context.Context, slateclient.QueueReadRequestObject) (slateclient.QueueReadResponseObject, error) {
	return slateclient.QueueRead200ApplicationVndFleetResourcePlusJSONResponse{Body: recorded[slateclient.QueueOfResources](a, "GET /queue")}, nil
}

func (a recordedAnswers) IssuesUpdate(context.Context, slateclient.IssuesUpdateRequestObject) (slateclient.IssuesUpdateResponseObject, error) {
	return slateclient.IssuesUpdate200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.IssueResourceWritten](a, "PATCH /issues/{id}")), nil
}

// RecordsJudgeBenefit answers the recorded judgment with a warning, so a test sees it reach stderr.
func (a recordedAnswers) RecordsJudgeBenefit(context.Context, slateclient.RecordsJudgeBenefitRequestObject) (slateclient.RecordsJudgeBenefitResponseObject, error) {
	return slateclient.RecordsJudgeBenefit200ApplicationVndFleetResourcePlusJSONResponse(a.judged()), nil
}

func (a recordedAnswers) judged() slateclient.RecordResourceWritten {
	judged := recorded[slateclient.RecordResourceWritten](a, "PUT /records/{number}/benefit")
	judged.Warnings = append(judged.Warnings, slateclient.WriteEffect{Code: "benefit_rejudged", Message: "#5's benefit was judged before."})
	return judged
}

func (a recordedAnswers) InitiativesPin(context.Context, slateclient.InitiativesPinRequestObject) (slateclient.InitiativesPinResponseObject, error) {
	return slateclient.InitiativesPin200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.InitiativeResourceWritten](a, "POST /initiatives/{id}/pin")), nil
}

func (a recordedAnswers) IdeasUpdate(context.Context, slateclient.IdeasUpdateRequestObject) (slateclient.IdeasUpdateResponseObject, error) {
	return slateclient.IdeasUpdate200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.IdeaResourceWritten](a, "PATCH /ideas/{id}")), nil
}

func (a recordedAnswers) PursuitsUpdate(context.Context, slateclient.PursuitsUpdateRequestObject) (slateclient.PursuitsUpdateResponseObject, error) {
	return slateclient.PursuitsUpdate200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.PursuitResourceWritten](a, "PATCH /pursuits/{ref}")), nil
}

func (a recordedAnswers) RecordsAddDependency(context.Context, slateclient.RecordsAddDependencyRequestObject) (slateclient.RecordsAddDependencyResponseObject, error) {
	return slateclient.RecordsAddDependency201ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.RecordResourceWritten](a, "POST /records/{ref}/dependencies")), nil
}

func (a recordedAnswers) IdeasPromote(context.Context, slateclient.IdeasPromoteRequestObject) (slateclient.IdeasPromoteResponseObject, error) {
	return slateclient.IdeasPromote200ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.RecordResourceWritten](a, "POST /ideas/{id}/promote")), nil
}

func (a recordedAnswers) WorklogsStart(context.Context, slateclient.WorklogsStartRequestObject) (slateclient.WorklogsStartResponseObject, error) {
	return slateclient.WorklogsStart201ApplicationVndFleetResourcePlusJSONResponse(recorded[slateclient.WorklogResourceWritten](a, "POST /worklogs")), nil
}

func (a recordedAnswers) ClaimsHoldClaim(context.Context, slateclient.ClaimsHoldClaimRequestObject) (slateclient.ClaimsHoldClaimResponseObject, error) {
	return slateclient.ClaimsHoldClaim200JSONResponse(recorded[slateclient.ClaimWritten](a, "POST /claims")), nil
}

// strictly decodes into T, refusing a key T lacks, as a Go reader of the CLI's --json does, and
// answers T written again, so what the fake served and what the CLI printed compare as T.
func strictly[T any](out []byte) ([]byte, error) {
	decoder := json.NewDecoder(bytes.NewReader(out))
	decoder.DisallowUnknownFields()
	var value T
	if err := decoder.Decode(&value); err != nil {
		return nil, err
	}
	return json.Marshal(value)
}

// Each --json command prints the API's resource answer unchanged, so client/'s
// generated type decodes it. A record summary keeps its shape, and a write's
// warnings still reach stderr.
func TestJSONPrintsEachAnswerAsTheAPIServesIt(t *testing.T) {
	answers := readRecordedAnswers(t)
	server := slatefake.Serve(t, answers)
	handToken(t, server.URL, "handed-access-token")

	cases := []struct {
		row     string
		args    []string
		served  string
		decode  func([]byte) ([]byte, error)
		warning string
	}{
		{"one record", []string{"show", "20", "--json"}, "GET /records/{number} issue", strictly[slateclient.IssueResource], ""},
		{"one record", []string{"show", "6", "--json"}, "GET /records/{number} initiative", strictly[slateclient.InitiativeResource], ""},
		{"one record", []string{"show", "11", "--json"}, "GET /records/{number} idea", strictly[slateclient.IdeaResource], ""},
		{"one record", []string{"show", "13", "--json"}, "GET /records/{number} pursuit", strictly[slateclient.PursuitResource], ""},
		{"one record", []string{"show", "3.1", "--json"}, "GET /worklogs/{name}", strictly[slateclient.WorklogResource], ""},
		{"one record", []string{"issues", "show", "17", "--json", "--changes", "5"}, "GET /issues/{id}", strictly[slateclient.IssueResource], ""},
		{"one record", []string{"ideas", "show", "11", "--json"}, "GET /records/{number} idea", strictly[slateclient.IdeaResource], ""},
		{"one record", []string{"initiatives", "show", "6", "--json"}, "GET /records/{number} initiative", strictly[slateclient.InitiativeResource], ""},
		{"one record", []string{"pursuits", "show", "13", "--json"}, "GET /records/{number} pursuit", strictly[slateclient.PursuitResource], ""},
		{"one record", []string{"worklogs", "show", "3.1", "--json"}, "GET /worklogs/{name}", strictly[slateclient.WorklogResource], ""},
		{"one record", []string{"worklogs", "current", "--session", "s", "--json"}, "GET /worklogs/{name}", strictly[slateclient.WorklogResource], ""},
		{"a list", []string{"issues", "list", "--json"}, "GET /issues", strictly[slateclient.IssueResourceList], ""},
		{"a list", []string{"ideas", "list", "--json"}, "GET /ideas", strictly[slateclient.IdeaResourceList], ""},
		{"a list", []string{"initiatives", "list", "--json"}, "GET /initiatives", strictly[slateclient.InitiativeResourceList], ""},
		{"a list", []string{"pursuits", "list", "--json"}, "GET /pursuits", strictly[slateclient.PursuitResourceList], ""},
		{"a list", []string{"worklogs", "list", "--json"}, "GET /worklogs", strictly[slateclient.WorklogResourceList], ""},
		{"a write", []string{"issues", "edit", "5", "--title", "A title", "--json"}, "PATCH /issues/{id}", strictly[slateclient.IssueResourceWritten], ""},
		{"a write", []string{"initiatives", "pin", "6", "--json"}, "POST /initiatives/{id}/pin", strictly[slateclient.InitiativeResourceWritten], ""},
		{"a write", []string{"ideas", "edit", "11", "--title", "A title", "--json"}, "PATCH /ideas/{id}", strictly[slateclient.IdeaResourceWritten], ""},
		{"a write", []string{"pursuits", "edit", "13", "--name", "A name", "--json"}, "PATCH /pursuits/{ref}", strictly[slateclient.PursuitResourceWritten], ""},
		{"a write", []string{"dependencies", "add", "5", "--depends-on", "4", "--json"}, "POST /records/{ref}/dependencies", strictly[slateclient.RecordResourceWritten], ""},
		{"a write", []string{"ideas", "promote", "12", "--summary", "It ships", "--json"}, "POST /ideas/{id}/promote", strictly[slateclient.RecordResourceWritten], "reads like #12"},
		{"a write", []string{"worklogs", "start", "22", "--json"}, "POST /worklogs", strictly[slateclient.WorklogResourceWritten], ""},
		{"a view", []string{"search", "chain", "--json"}, "GET /records", strictly[slateclient.RecordResourceList], ""},
		{"a view", []string{"next", "--json"}, "GET /queue", strictly[slateclient.QueueOfResources], ""},
		{"a view", []string{"initiatives", "progress", "--json"}, "GET /initiatives/progress", strictly[slateclient.InitiativeProgressResourceList], ""},
		{"a record summary", []string{"claims", "hold", "6", "--json"}, "POST /claims", strictly[slateclient.ClaimWritten], "already holds #6"},
	}
	for _, c := range cases {
		t.Run(c.row+"/"+strings.Join(c.args, " "), func(t *testing.T) {
			out, errs, err := runCapturing(t, c.args...)
			if err != nil {
				t.Fatal(err)
			}
			printed, err := c.decode([]byte(out))
			if err != nil {
				t.Fatalf("printed what its generated type refuses: %v", err)
			}
			if served, _ := c.decode(answers.answers[c.served]); !bytes.Equal(printed, served) {
				t.Errorf("printed %s, not the API's answer %s", printed, served)
			}
			if c.warning != "" && (!strings.HasPrefix(errs, "Warning: ") || !strings.Contains(errs, c.warning)) {
				t.Errorf("wrote %q to stderr; want a warning naming %q", errs, c.warning)
			}
		})
	}

	// An edit carrying a judgment prints the judgment's resource answer, read after both writes.
	out, errs, err := runCapturing(t, "issues", "edit", "5", "--title", "A title", "--benefit-per-week", "2", "--benefit-reason", "it saves a review a week", "--json")
	printed, decodeErr := strictly[slateclient.RecordResourceWritten]([]byte(out))
	served, _ := json.Marshal(answers.judged())
	if err != nil || decodeErr != nil || !bytes.Equal(printed, served) || !strings.Contains(errs, "Warning: #5's benefit was judged before.") {
		t.Errorf("issues edit with a judgment --json = %q, stderr %q, %v, %v; want the judgment's answer %s and its warning", out, errs, err, decodeErr, served)
	}
}

// batchAnswers serves the recorded batch read with its bytes unchanged, as the API answers a cut,
// and keeps what the request asked for. Where unserved is set, the batch route answers it, as an
// API older than the batch read does.
type batchAnswers struct {
	recordedAnswers
	asked    *slateclient.RecordsReadBatchParams
	unserved *rawAnswer
}

func (a batchAnswers) RecordsReadBatch(_ context.Context, r slateclient.RecordsReadBatchRequestObject) (slateclient.RecordsReadBatchResponseObject, error) {
	if a.unserved != nil {
		return *a.unserved, nil
	}
	*a.asked = r.Params
	return rawAnswer{http.StatusOK, transport.ResourceMediaType, a.answers["GET /records/batch"]}, nil
}

type rawAnswer struct {
	status      int
	contentType string
	body        json.RawMessage
}

func (a rawAnswer) VisitRecordsReadBatchResponse(w http.ResponseWriter) error {
	w.Header().Set("Content-Type", a.contentType)
	w.Header().Set(transport.FieldsHeader, "spec.title,status.state,status.conditions,status.claim,metadata.owners")
	w.WriteHeader(a.status)
	_, err := w.Write(a.body)
	return err
}

// Several numbers read in one batch print each record that answered as its own resource, cut as
// asked, with a retired number's record under the number it leads to. Each number that answered
// no record prints its error line to stderr in its place, and the command exits 1.
func TestShowSeveralReadsThemInOneBatch(t *testing.T) {
	answers := readRecordedAnswers(t)
	var asked slateclient.RecordsReadBatchParams
	server := slatefake.Serve(t, batchAnswers{recordedAnswers: answers, asked: &asked})
	handToken(t, server.URL, "handed-access-token")

	out, errs, err := runCapturing(t, "show", "20", "25", "999999", "22", "--json", "--fields", "header")
	var served struct {
		Items  []json.RawMessage
		Failed []struct{ Error string }
	}
	if err := json.Unmarshal(answers.answers["GET /records/batch"], &served); err != nil || len(served.Items) != 2 || len(served.Failed) != 1 {
		t.Fatalf("the recorded batch holds %d items and %d failed, %v; want the issue, the folded idea's initiative and one failed", len(served.Items), len(served.Failed), err)
	}
	var want bytes.Buffer
	for _, item := range served.Items {
		if err := printBody(&want, item); err != nil {
			t.Fatal(err)
		}
	}
	if !linesName(errs, []string{"999999"}, []string{"22", served.Failed[0].Error}) || out != want.String() || exitCodeFor(err) != 1 {
		t.Errorf("show 20 25 999999 22 --json --fields header = %q, stderr %q, exit %d; want %q, a line naming 999999, one naming 22 and its error, exit 1", out, errs, exitCodeFor(err), want.String())
	}
	if !slices.Equal(asked.Number, []string{"20", "25", "999999", "22"}) || asked.Fields == nil || *asked.Fields != "header" {
		t.Errorf("the batch read asked for %v with fields %v; want the four numbers in order and header", asked.Number, asked.Fields)
	}
}

// An API older than the batch read answers its route 422, reading `batch` as a record number, or
// 404 where no route answers it. Each reads several numbers one at a time, and each record still prints.
func TestShowSeveralReadsEachAloneFromAnAPIWithNoBatchRead(t *testing.T) {
	answers := readRecordedAnswers(t)
	var want []string
	for _, key := range []string{"GET /records/{number} issue", "GET /records/{number} initiative"} {
		served, _ := strictly[slateclient.RecordResource](answers.answers[key])
		want = append(want, string(served))
	}
	refused := func(status int, body string) slateclient.StrictServerInterface {
		return batchAnswers{recordedAnswers: answers, unserved: &rawAnswer{status, "application/json", json.RawMessage(body)}}
	}
	for status, fake := range map[int]slateclient.StrictServerInterface{
		http.StatusUnprocessableEntity: refused(http.StatusUnprocessableEntity, `{"error":"Unprocessable Content","message":"'batch' is not a record number"}`),
		http.StatusNotFound:            refused(http.StatusNotFound, `{"error":"Not Found","message":"no route answers /api/v1/records/batch"}`),
	} {
		server := slatefake.Serve(t, fake)
		handToken(t, server.URL, "handed-access-token")
		out, errs, err := runCapturing(t, "show", "20", "6", "--json")
		if printed := documentsAs[slateclient.RecordResource](t, out); err != nil || errs != "" || !slices.Equal(printed, want) {
			t.Errorf("show 20 6 --json where the batch route answers %d = %q, stderr %q, %v; want both records from reads of one", status, out, errs, err)
		}
	}
}

// linesName reports whether errs holds one line for each entry of named, in turn, and each line names
// every value of its entry.
func linesName(errs string, named ...[]string) bool {
	lines := strings.Split(strings.TrimSuffix(errs, "\n"), "\n")
	if len(lines) != len(named) {
		return false
	}
	for i, values := range named {
		for _, value := range values {
			if !strings.Contains(lines[i], value) {
				return false
			}
		}
	}
	return true
}

// documentsAs is each JSON document that out holds in turn, decoded as T and written again.
func documentsAs[T any](t *testing.T, out string) []string {
	t.Helper()
	var documents []string
	decoder := json.NewDecoder(strings.NewReader(out))
	for decoder.More() {
		var document json.RawMessage
		if err := decoder.Decode(&document); err != nil {
			t.Fatalf("printed what is not JSON: %v", err)
		}
		written, err := strictly[T](document)
		if err != nil {
			t.Fatalf("printed what its generated type refuses: %v", err)
		}
		documents = append(documents, string(written))
	}
	return documents
}

func runCapturing(t *testing.T, args ...string) (string, string, error) {
	t.Helper()
	root := NewRootCommand()
	var out, errs bytes.Buffer
	root.SetOut(&out)
	root.SetErr(&errs)
	root.SetArgs(args)
	err := root.Execute()
	return out.String(), errs.String(), err
}

// An API older than the resource answers answers JSON under either Accept, so --json fails with
// exit 1 naming the release it needs, and prints nothing.
func TestJSONRefusesAnAPIOlderThanTheResourceAnswers(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"kind":"issue","number":412,"record":{"number":412,"title":"t","status":"open"}}`))
	}))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-access-token")

	out, _, err := runCapturing(t, "show", "412", "--json")
	if err == nil || !strings.Contains(err.Error(), transport.FirstReleaseServingResources) || exitCodeFor(err) != 1 || out != "" {
		t.Errorf("show 412 --json against an older API = %q, %v (exit %d); want exit 1 naming %s and nothing printed",
			out, err, exitCodeFor(err), transport.FirstReleaseServingResources)
	}
}

// `slate ideas create --json` sent to an API older than the resource answers: the API files the
// idea before it answers JSON, so the error names the idea it filed, and a rerun would file another.
func TestJSONWriteToAnOlderAPISaysTheWriteTookEffect(t *testing.T) {
	var writes atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writes.Add(1)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusCreated)
		_, _ = w.Write([]byte(`{"idea":{"number":501,"title":"Ideas land once"},"side_effects":[],"warnings":[]}`))
	}))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-access-token")

	out, _, err := runCapturing(t, "ideas", "create", "--title", "Ideas land once", "--json")
	if err == nil || !strings.Contains(err.Error(), "The write took effect on #501") || exitCodeFor(err) != 1 || out != "" {
		t.Errorf("ideas create --json against an older API = %q, %v (exit %d); want exit 1 saying the write took effect on #501",
			out, err, exitCodeFor(err))
	}
	if writes.Load() != 1 {
		t.Errorf("the older API took %d requests, want the one write", writes.Load())
	}
}
