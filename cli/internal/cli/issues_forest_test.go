package cli

import (
	"context"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"

	"github.com/datapointchris/slate/cli/internal/workforest"
)

// forestAnswers serves one two-member issue, its claim, and the one worklog
// that holding it opens, which keeps every link it is sent.
type forestAnswers struct {
	slateclient.StrictServerInterface
	mu      sync.Mutex
	issue   slateclient.IssueDetail
	worklog slateclient.Worklog
	holds   int
}

func newForestAnswers(number int, landing string, repos ...string) *forestAnswers {
	description := "Carry one change across two repos.\n\nLands: " + landing
	answers := &forestAnswers{
		issue: slateclient.IssueDetail{
			Number: number, Title: "Carry the change across repos", Description: &description, Status: "open",
			Landing: slateclient.Landing{Kind: landing},
		},
		worklog: slateclient.Worklog{Name: "412.1", RecordNumber: number, State: "live", Links: []slateclient.WorklogLink{}},
	}
	for _, repo := range repos {
		answers.issue.Footprint = append(answers.issue.Footprint, slateclient.FootprintMember{Repo: repo, Paths: []string{}, JoinedBy: "declared"})
	}
	return answers
}

func (f *forestAnswers) IssuesReadOne(context.Context, slateclient.IssuesReadOneRequestObject) (slateclient.IssuesReadOneResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slateclient.IssuesReadOne200JSONResponse(f.issue), nil
}

func (f *forestAnswers) ClaimsHoldClaim(_ context.Context, r slateclient.ClaimsHoldClaimRequestObject) (slateclient.ClaimsHoldClaimResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.holds++
	now := time.Now()
	claim := slateclient.Claim{Holder: r.Body.Holder, Session: r.Body.Session, State: "live", RecordNumber: f.issue.Number, StartedTS: now, ExpiresTS: now.Add(time.Hour)}
	f.issue.Claim, f.worklog.Claim = &claim, &claim
	return slateclient.ClaimsHoldClaim200JSONResponse{Claim: &slateclient.ClaimOnRecord{
		Holder: claim.Holder, Session: claim.Session, State: "live", RecordNumber: f.issue.Number, StartedTS: now, ExpiresTS: claim.ExpiresTS,
		Record: slateclient.RecordSummary{Number: f.issue.Number, Kind: "issue", Title: f.issue.Title},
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

// start lays out a forest of both repos and holds the claim once. push opens a
// pull request per member, each naming its sibling and the session, and links
// both. A session then writes its own section into a body, and a second push
// keeps it. The issue lands through a review round, so land refuses until a
// round's comment stands on each pull request. It then merges them in worktree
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

	if _, _, err = runCapturing(t, "issues", "land", "412"); err == nil || !strings.Contains(err.Error(), "no review round has finished") || len(readGHState(t).Merged) != 0 {
		t.Fatalf("issues land before any round = %v, merged %v; want a refusal naming the round, and nothing merged", err, readGHState(t).Merged)
	}
	state = readGHState(t)
	for _, pr := range state.PullRequests {
		pr.Comments = append(pr.Comments, ghComment{Body: reviewRoundMarker + "v6 round=1 -->\n## PR review round 1"})
	}
	writeGHState(t, state)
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
