package cli

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"

	"github.com/datapointchris/slate/cli/internal/transport"
	"github.com/datapointchris/slate/cli/internal/workforest"
)

// forestAnswers serves one two-member issue, its claim, the one worklog that
// holding it opens, which keeps every link it is sent, and its documents.
type forestAnswers struct {
	slateclient.StrictServerInterface
	mu        sync.Mutex
	number    int
	issue     slateclient.IssueResource
	worklog   slateclient.Worklog
	holds     int
	documents []slateclient.ListedDocument
}

func newForestAnswers(number int, landing string, repos ...string) *forestAnswers {
	description := "Carry one change across two repos.\n\nLands: " + landing
	answers := &forestAnswers{
		number: number,
		issue: slateclient.IssueResource{
			Metadata: slateclient.ResourceMetadata{Identifiers: slateclient.ResourceIdentifiers{SlateRecord: &number}},
			Spec:     slateclient.IssueSpec{Title: "Carry the change across repos", Description: &description},
			Status:   slateclient.IssueStatus{State: "open", Landing: slateclient.Landing{Kind: landing}},
		},
		worklog: slateclient.Worklog{Name: "412.1", RecordNumber: number, State: "live", Links: []slateclient.WorklogLink{}},
	}
	for _, repo := range repos {
		answers.issue.Spec.Footprint = append(answers.issue.Spec.Footprint, slateclient.FootprintMember{Repo: repo, Paths: []string{}, JoinedBy: "declared", IsDeclared: true})
	}
	return answers
}

func (f *forestAnswers) IssuesReadOne(_ context.Context, r slateclient.IssuesReadOneRequestObject) (slateclient.IssuesReadOneResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if r.Params.Fields == nil {
		return nil, fmt.Errorf("read #%d whole; a forest verb names the fields it reads", f.number)
	}
	whole, err := json.Marshal(f.issue)
	if err != nil {
		return nil, err
	}
	return cutIssueAnswer{body: cutResourceBody(whole, *r.Params.Fields), fields: *r.Params.Fields}, nil
}

// cutIssueAnswer answers an issue read under the resource media type, cut to the fields asked for
// and naming them, as the API does.
type cutIssueAnswer struct {
	body   []byte
	fields string
}

func (a cutIssueAnswer) VisitIssuesReadOneResponse(w http.ResponseWriter) error {
	w.Header().Set("Content-Type", transport.ResourceMediaType)
	w.Header().Set(transport.FieldsHeader, a.fields)
	w.WriteHeader(http.StatusOK)
	_, err := w.Write(a.body)
	return err
}

func (f *forestAnswers) ClaimsHoldClaim(_ context.Context, r slateclient.ClaimsHoldClaimRequestObject) (slateclient.ClaimsHoldClaimResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.holds++
	now := time.Now()
	claim := slateclient.Claim{Holder: r.Body.Holder, Session: r.Body.Session, State: "live", RecordNumber: f.number, StartedTS: now, ExpiresTS: now.Add(time.Hour)}
	f.issue.Status.Claim, f.worklog.Claim = &claim, &claim
	return slateclient.ClaimsHoldClaim200JSONResponse{Claim: &slateclient.ClaimOnRecord{
		Holder: claim.Holder, Session: claim.Session, State: "live", RecordNumber: f.number, StartedTS: now, ExpiresTS: claim.ExpiresTS,
		Record: slateclient.RecordSummary{Number: f.number, Kind: "issue", Title: f.issue.Spec.Title},
	}}, nil
}

func (f *forestAnswers) WorklogsReadMany(context.Context, slateclient.WorklogsReadManyRequestObject) (slateclient.WorklogsReadManyResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slateclient.WorklogsReadMany200JSONResponse{Body: []slateclient.Worklog{f.worklog}}, nil
}

func (f *forestAnswers) WorklogsLinkToWorklog(_ context.Context, r slateclient.WorklogsLinkToWorklogRequestObject) (slateclient.WorklogsLinkToWorklogResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.worklog.Links = append(f.worklog.Links, slateclient.WorklogLink{Kind: string(r.Body.Kind), Ref: r.Body.Ref, Repo: r.Body.Repo, Session: r.Body.Session, LinkedBy: r.Body.LinkedBy})
	return slateclient.WorklogsLinkToWorklog200JSONResponse{Worklog: f.worklog}, nil
}

func (f *forestAnswers) DocumentsReadMany(context.Context, slateclient.DocumentsReadManyRequestObject) (slateclient.DocumentsReadManyResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slateclient.DocumentsReadMany200JSONResponse{Body: append([]slateclient.ListedDocument{}, f.documents...)}, nil
}

// writeRound keeps a review-round document whose fields name each pull request, finished where finished is set.
func (f *forestAnswers) writeRound(round int, finished string, prs ...*ghPullRequest) {
	f.mu.Lock()
	defer f.mu.Unlock()
	named := []any{}
	for _, pr := range prs {
		named = append(named, map[string]any{"repo": pr.Repo, "number": pr.Number, "url": pr.URL, "head": pr.HeadRefOid})
	}
	fields := map[string]any{"round": round, "issue": f.number, "finished": finished, "pull_requests": named}
	name := fmt.Sprintf("round-%d", round)
	f.documents = append(f.documents, slateclient.ListedDocument{
		Address: fmt.Sprintf("%d/%s", f.number, name), Name: name, Kind: "review-round", RecordNumber: f.number,
		Latest: slateclient.DocumentVersionSummary{Version: 1, Fields: &fields},
	})
}

func (f *forestAnswers) links(kind string) []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	var refs []string
	for _, link := range f.worklog.Links {
		if link.Kind == kind {
			refs = append(refs, *link.Repo+" "+link.Ref)
		}
	}
	return refs
}

// A description that cites a record's number opens no pull request, since the
// body becomes the merge commit. push --draft --body-file then opens a draft
// whose body opens with the file, and links it.
func TestIssuesPushOpensADraftWithABodyFromAFileWhereTheDescriptionCitesARecord(t *testing.T) {
	newForestFixture(t, "alpha")
	answers := newForestAnswers(412, landsAsPullRequestAndRound, "alpha")
	cites := "Carry one change, after 6236 lands."
	answers.issue.Spec.Description = &cites
	handToken(t, slatefake.Serve(t, answers).URL, "handed-access-token")
	out, _, err := runCapturing(t, "issues", "start", "412")
	if err != nil {
		t.Fatalf("issues start: %v", err)
	}
	commit(t, filepath.Join(strings.TrimSpace(out), "alpha"), "a.txt", "feat: add a")

	_, _, err = runCapturing(t, "issues", "push", "412", "--draft")
	if err == nil || len(readGHState(t).PullRequests) != 0 || len(answers.links("pull_request")) != 0 {
		t.Fatalf("issues push --draft = %v; want a refusal, and nothing opened or linked", err)
	}
	body := filepath.Join(t.TempDir(), "body.md")
	if err := os.WriteFile(body, []byte("Carry one change across repos.\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if out, _, err = runCapturing(t, "issues", "push", "412", "--draft", "--body-file", body); err != nil {
		t.Fatalf("issues push --draft --body-file: %v\n%s", err, out)
	}
	opened := readGHState(t).PullRequests
	if len(opened) != 1 || !opened[0].IsDraft || !strings.HasPrefix(opened[0].Body, "Carry one change across repos.\n") || strings.Contains(opened[0].Body, "6236") {
		t.Errorf("issues push --draft --body-file opened %+v; want one draft whose body opens with the file", opened)
	}
	if linked := answers.links("pull_request"); len(linked) != 1 {
		t.Errorf("issues push --body-file linked %v, want its pull request", linked)
	}
}

// start lays out a forest of both repos and holds the claim once. push opens a
// pull request per member, each naming its sibling and the session, and links
// both. A session then writes its own section into a body, and a second push
// keeps it. The issue lands through a review round, so land refuses until a
// finished review-round document names each pull request. review refuses
// before push, and after it asks fleet for one round over the issue. land then merges them in worktree
// forest order's order, which here reverses the footprint's, and links both
// landings. A second run of each changes nothing.
func TestIssuesStartPushLandCarryATwoRepoChange(t *testing.T) {
	newForestFixture(t, "alpha", "beta")
	const session = "0f6e2a4c-1b3d-4e5f-8a9b-0c1d2e3f4a5b"
	t.Setenv(claudeCodeSessionEnv, session)
	answers := newForestAnswers(412, landsAsPullRequestAndRound, "alpha", "beta")
	handToken(t, slatefake.Serve(t, answers).URL, "handed-access-token")

	out, errs, err := runCapturing(t, "issues", "start", "412")
	root := strings.TrimSpace(out)
	if err != nil || !strings.Contains(errs, "added alpha to "+root) || !strings.Contains(errs, "added beta to "+root) {
		t.Fatalf("issues start = %q, stderr %q, %v; want the root, and each member added", out, errs, err)
	}
	laid, err := workforest.Read(root)
	if err != nil || laid.Footprint.Label != "412" || !laid.Has("alpha") || !laid.Has("beta") || filepath.Base(root) != "carry-the-change-across-repos" {
		t.Fatalf("the root %s reads %+v (%v); want label 412, a tree of each member, and the title's slug", root, laid, err)
	}
	again, errs, err := runCapturing(t, "issues", "start", "412")
	if err != nil || strings.TrimSpace(again) != root || strings.Contains(errs, "added") || answers.holds != 1 {
		t.Errorf("a second issues start = %q, stderr %q, %v after %d holds; want the same root, nothing added, one hold", again, errs, err, answers.holds)
	}

	commit(t, filepath.Join(root, "alpha"), "a.txt", "feat: add a")
	commit(t, filepath.Join(root, "beta"), "b.txt", "fix: add b")
	diff, _, err := runCapturing(t, "issues", "diff", "412")
	if err != nil || !strings.Contains(diff, "+++ b/alpha/a.txt") || !strings.Contains(diff, "+++ b/beta/b.txt") {
		t.Errorf("issues diff = %q, %v; want both files named from the root", diff, err)
	}

	if _, _, err = runCapturing(t, "issues", "review", "412"); err == nil || err.Error() != "412 has no open pull request; run slate issues push 412" || len(readFleetCalls(t)) != 0 {
		t.Errorf("issues review before push = %v, fleet ran %v; want the refusal naming push, and no fleet call", err, readFleetCalls(t))
	}

	if out, _, err = runCapturing(t, "issues", "push", "412"); err != nil {
		t.Fatalf("issues push: %v\n%s", err, out)
	}
	opened := readGHState(t).PullRequests
	if len(opened) != 2 {
		t.Fatalf("issues push opened %d pull requests, want 2:\n%s", len(opened), out)
	}
	for i, pr := range opened {
		sibling := opened[1-i]
		if !strings.Contains(pr.Body, "Opened by Claude Code session "+session+".") || !strings.Contains(pr.Body, sibling.URL) ||
			!strings.HasPrefix(pr.Body, "Carry one change across two repos.") {
			t.Errorf("%s's body = %q; want the description, %s and the session marker", pr.URL, pr.Body, sibling.URL)
		}
	}
	titles := map[string]string{}
	for _, pr := range opened {
		titles[pr.Repo] = pr.Title
	}
	if titles["alpha"] != "feat: carry the change across repos" || titles["beta"] != "fix: carry the change across repos" {
		t.Errorf("the titles are %v; want each member's strongest commit type before the issue's title", titles)
	}
	if linked := answers.links("pull_request"); len(linked) != 2 {
		t.Errorf("issues push linked %v, want both pull requests", linked)
	}
	state := readGHState(t)
	state.PullRequests[0].Body += "\n## How it was verified\n\nran go test ./...\n"
	writeGHState(t, state)
	again, _, err = runCapturing(t, "issues", "push", "412")
	if err != nil || !reflect.DeepEqual(readGHState(t), state) || len(answers.links("pull_request")) != 2 || strings.Contains(again, "linked") {
		t.Errorf("a second issues push = %q, %v; want every pull request, its session's section, and each link as it stood", again, err)
	}

	reviewed, _, err := runCapturing(t, "issues", "review", "412")
	want := [][]string{{"agents", "pr-review", "dispatch", "--issue", "412", "--worklog", "412.1"}}
	if err != nil || !reflect.DeepEqual(readFleetCalls(t), want) || !strings.Contains(reviewed, opened[0].URL) || !strings.Contains(reviewed, opened[1].URL) {
		t.Errorf("issues review = %q, %v, fleet ran %v; want both pull requests printed and one dispatch over the issue", reviewed, err, readFleetCalls(t))
	}

	answers.writeRound(1, "", opened...)
	if _, _, err = runCapturing(t, "issues", "land", "412"); err == nil || !strings.Contains(err.Error(), "no review round has finished") || len(readGHState(t).Merged) != 0 {
		t.Fatalf("issues land before any round finished = %v, merged %v; want a refusal naming the round, and nothing merged", err, readGHState(t).Merged)
	}
	answers.writeRound(2, "2026-12-20T10:00:00Z", opened...)
	if out, _, err = runCapturing(t, "issues", "land", "412"); err != nil {
		t.Fatalf("issues land: %v\n%s", err, out)
	}
	if merged := readGHState(t).Merged; !slices.Equal(merged, []string{"beta", "alpha"}) {
		t.Errorf("issues land merged %v, want worktree forest order's beta, then alpha:\n%s", merged, out)
	}
	if landed := answers.links("landing"); len(landed) != 2 || !strings.HasPrefix(landed[0], "beta ") {
		t.Errorf("issues land linked %v, want beta's landing, then alpha's", landed)
	}
	again, _, err = runCapturing(t, "issues", "land", "412")
	if err != nil || strings.TrimSpace(again) != "already landed" || len(readGHState(t).Merged) != 2 || len(answers.links("landing")) != 2 {
		t.Errorf("a second issues land = %q, %v; want already landed, and nothing more merged or linked", again, err)
	}
}
