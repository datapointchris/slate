package cli

import (
	"context"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/pullrequests"
	"github.com/datapointchris/slate/cli/internal/workforest"
)

// forestIssue reads the issue a forest verb carries, refusing one with no member.
func forestIssue(cmd *cobra.Command, client *api.Client, ref string) (api.IssueDetail, error) {
	issue, err := client.GetIssue(cmd.Context(), ref, issueZone(), nil)
	if err != nil {
		return api.IssueDetail{}, handleArgumentAPIError(err)
	}
	if len(issue.Footprint) == 0 {
		return api.IssueDetail{}, fmt.Errorf("%d has no members; add one with slate issues edit --repo", issue.Number)
	}
	return issue, nil
}

// forestLabel is the label slate writes into an issue's footprint file, which finds its forest again.
func forestLabel(issue api.IssueDetail) string { return strconv.Itoa(issue.Number) }

// issueForest is the forest slate issues start laid out for the issue, or nil where none stands.
func issueForest(issue api.IssueDetail) (*workforest.Root, error) {
	return workforest.Find(forestLabel(issue))
}

// noForest is the refusal of a verb that needs the forest standing.
func noForest(issue api.IssueDetail) error {
	return fmt.Errorf("%d has no forest; run slate issues start %d", issue.Number, issue.Number)
}

// requireTrees refuses an issue whose member has no tree under the root.
func requireTrees(issue api.IssueDetail, root *workforest.Root) error {
	for _, member := range issue.Footprint {
		if !root.Has(member.Repo) {
			return fmt.Errorf("%s has no tree in %s; run slate issues start %d", member.Repo, root.Path, issue.Number)
		}
	}
	return nil
}

// forestChange is the change diff, push and land each carry: the forest, and
// its members in worktree forest order's order with the requirements that set it.
type forestChange struct {
	root  *workforest.Root
	order workforest.Order
}

// readForestChange reads the issue's change from its forest. It refuses an
// issue member with no tree. It also refuses a member that the forest holds
// with commits and the issue's footprint leaves out, because worktree forest
// push and land carry every member the forest holds.
func readForestChange(ctx context.Context, issue api.IssueDetail, root *workforest.Root) (forestChange, error) {
	if err := requireTrees(issue, root); err != nil {
		return forestChange{}, err
	}
	named := map[string]bool{}
	for _, member := range issue.Footprint {
		named[member.Repo] = true
	}
	for _, name := range root.Names() {
		if named[name] || !root.Has(name) {
			continue
		}
		ahead, err := root.Ahead(ctx, name)
		if err != nil {
			return forestChange{}, err
		}
		if ahead > 0 {
			return forestChange{}, fmt.Errorf("%s holds %d commit(s) in %s, and %d's footprint leaves it out; name it again with slate issues edit %d --repo, or drop its commits",
				name, ahead, root.Path, issue.Number, issue.Number)
		}
	}
	order, err := root.Order(ctx)
	if err != nil {
		return forestChange{}, err
	}
	return forestChange{root: root, order: order}, nil
}

// memberPullRequest is the pull request carrying a member's part of the
// change, among those on the forest's branch: an open one the issue links,
// else a merged one it links, else an open one it does not link yet. A merged
// or closed one it does not link is another change's, from an earlier branch
// of the same name.
func memberPullRequest(found []pullrequests.PullRequest, branch string, links *issueLinks) *pullrequests.PullRequest {
	var linkedMerged, unlinkedOpen *pullrequests.PullRequest
	for i := range found {
		pr := &found[i]
		if pr.HeadRefName != branch {
			continue
		}
		linked := links.holds(api.WorklogLinkPullRequest, pr.URL)
		switch {
		case linked && pr.State == pullrequests.StateOpen:
			return pr
		case linked && pr.State == pullrequests.StateMerged && linkedMerged == nil:
			linkedMerged = pr
		case !linked && pr.State == pullrequests.StateOpen && unlinkedOpen == nil:
			unlinkedOpen = pr
		}
	}
	if linkedMerged != nil {
		return linkedMerged
	}
	return unlinkedOpen
}

// issueLinks is every link the issue's worklogs hold, newest worklog first.
type issueLinks struct {
	worklogs []api.Worklog
	added    []api.WorklogLink
}

func readIssueLinks(cmd *cobra.Command, client *api.Client, issue api.IssueDetail) (*issueLinks, error) {
	filter := api.WorklogFilter{Record: forestLabel(issue), State: api.WorklogStateAll}
	worklogs, err := client.ListWorklogs(cmd.Context(), filter, nil)
	if err != nil {
		return nil, handleAPIError(err)
	}
	return &issueLinks{worklogs: worklogs}, nil
}

func (l *issueLinks) all() []api.WorklogLink {
	links := append([]api.WorklogLink{}, l.added...)
	for _, worklog := range l.worklogs {
		links = append(links, worklog.Links...)
	}
	return links
}

// holds reports whether any worklog links ref as kind.
func (l *issueLinks) holds(kind, ref string) bool {
	for _, link := range l.all() {
		if link.Kind == kind && link.Ref == ref {
			return true
		}
	}
	return false
}

// landedIn reports whether a landing in repo is linked.
func (l *issueLinks) landedIn(repo string) bool {
	for _, link := range l.all() {
		if link.Kind == api.WorklogLinkLanding && link.Repo != nil && *link.Repo == repo {
			return true
		}
	}
	return false
}

// refs is each ref linked as kind, oldest link first, once each.
func (l *issueLinks) refs(kind string) []string {
	all := l.all()
	var refs []string
	for i := len(all) - 1; i >= 0; i-- {
		if all[i].Kind == kind && !slices.Contains(refs, all[i].Ref) {
			refs = append(refs, all[i].Ref)
		}
	}
	return refs
}

// target is the worklog a new link goes to: the live one whose claim this
// session holds, else the newest live one, else the newest.
func (l *issueLinks) target(issue api.IssueDetail) (string, error) {
	session := os.Getenv(claudeCodeSessionEnv)
	newestLive := ""
	for _, worklog := range l.worklogs {
		if string(worklog.State) != api.WorklogStateLive {
			continue
		}
		if session != "" && worklog.Claim != nil && worklog.Claim.Session != nil && *worklog.Claim.Session == session {
			return worklog.Name, nil
		}
		if newestLive == "" {
			newestLive = worklog.Name
		}
	}
	switch {
	case newestLive != "":
		return newestLive, nil
	case len(l.worklogs) > 0:
		return l.worklogs[0].Name, nil
	}
	return "", fmt.Errorf("%d has no worklog to link to; slate issues start %d holds its claim, which opens one", issue.Number, issue.Number)
}

// link records ref on worklog as kind, in repo, as this session.
func (l *issueLinks) link(cmd *cobra.Command, client *api.Client, worklog, kind, ref, repo string) error {
	linkedBy, err := narrowedActor(cmd, "linked-by", actorIdentity())
	if err != nil {
		return err
	}
	in := api.WorklogLinkInput{
		Kind: kind, Ref: ref, Repo: nonEmpty(repo), Session: nonEmpty(os.Getenv(claudeCodeSessionEnv)), LinkedBy: linkedBy,
	}
	written, err := client.LinkWorklog(cmd.Context(), worklog, in, issueZone())
	if err != nil {
		return fmt.Errorf("linking %s to %s: %w", ref, worklog, handleAPIError(err))
	}
	for _, warning := range written.Warnings {
		_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Warning: "+warning.Message)
	}
	l.added = append(l.added, api.WorklogLink{Kind: kind, Ref: ref, Repo: nonEmpty(repo)})
	return nil
}

// memberLines prints each member's line with the names in one column.
type memberLines struct {
	width int
	lines [][2]string
}

func newMemberLines(names []string) *memberLines {
	lines := &memberLines{}
	for _, name := range names {
		lines.width = max(lines.width, len(name))
	}
	return lines
}

func (m *memberLines) add(name, format string, args ...any) {
	m.width = max(m.width, len(name))
	m.lines = append(m.lines, [2]string{name, fmt.Sprintf(format, args...)})
}

func (m *memberLines) write(w io.Writer) {
	for _, line := range m.lines {
		_, _ = fmt.Fprintf(w, "%-*s  %s\n", m.width, line[0], line[1])
	}
}

// orderLine says the order members land in and what set it.
func orderLine(order workforest.Order) string {
	line := strings.Join(order.Members, ", ")
	if len(order.Requirements) == 0 {
		return line + "  (the footprint's order; no manifest joins two members)"
	}
	var edges []string
	for _, req := range order.Requirements {
		edges = append(edges, req.Member+" requires "+req.Sibling)
	}
	return line + "  (" + strings.Join(edges, ", ") + ")"
}
