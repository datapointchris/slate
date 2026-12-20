package cli

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/spf13/cobra"
	"golang.org/x/mod/modfile"
	"golang.org/x/mod/module"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/pullrequests"
	"github.com/datapointchris/slate/cli/internal/workforest"
)

// The routes an issue's Lands: line names, as its status.landing.kind reads.
const (
	landsOnMain                = "main"
	landsAsPullRequest         = "pull-request"
	landsAsPullRequestAndRound = "pull-request-with-round"
	landsNoCommit              = "no-commit"
)

// reviewRoundMarker opens the comment a fleet review round posts on a pull
// request once its reviewers and its synthesis have run. The claude repo's
// session_runtime/pr_review_round.py writes it, and reads a finished round by
// the same prefix.
const reviewRoundMarker = "<!-- pr-review-round "

func newIssuesLandCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "land <issue>",
		Short: "Land each member of an issue's workforest in require order, and link each landing",
		Long: "Lands the members in `worktree forest order`'s order: a library before the\n" +
			"member whose manifest requires it, and otherwise the footprint's order. The\n" +
			"issue's Lands: line picks the route.\n" +
			"\n" +
			"A pull request merges through gh as a merge commit once its merge state reads\n" +
			"CLEAN. A member whose state reads otherwise stops the landing there. Where the\n" +
			"Lands: line asks for a review round, a pull request merges only once a finished\n" +
			"review-round document on the issue names it, or a round's comment stands on it,\n" +
			"as a round on the bare pull request posts. A Go member stops the landing where its go.mod pins a\n" +
			"merged library at a commit whose module source differs from the merged head.\n" +
			"`push` re-pins it by the same test. The pull request a member lands is the one\n" +
			"the issue links on the forest's branch, else an open one there. A merged pull\n" +
			"request the issue does not link is another change's, and stays as it is.\n" +
			"\n" +
			"`main` lands every branch with `worktree forest land`, then reads from git\n" +
			"that origin's default branch holds each member's head.\n" +
			"\n" +
			"Each landing is linked to the issue's worklog. The merges are not atomic, and\n" +
			"no member waits on another's checks. A landing that stops leaves each merged\n" +
			"member merged and linked, and the next run lands the rest. Once every member\n" +
			"has landed it prints `already landed`.",
		Example:     "  slate issues land 5288",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead, scopeWorklogsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			issue, err := forestIssue(cmd, client, args[0])
			if err != nil {
				return err
			}
			route := issue.Landing.Kind
			switch route {
			case landsOnMain, landsAsPullRequest, landsAsPullRequestAndRound:
			case landsNoCommit:
				return fmt.Errorf("%d lands no commit, as its Lands: line says, so nothing merges", issue.Number)
			default:
				return fmt.Errorf("%d's description holds no Lands: line naming main or a pull request, so land has no route; add one, such as `Lands: a pull request.`", issue.Number)
			}
			links, err := readIssueLinks(cmd, client, issue)
			if err != nil {
				return err
			}
			root, err := issueForest(issue)
			if err != nil {
				return err
			}
			if root == nil {
				if len(links.refs(api.WorklogLinkLanding)) > 0 {
					_, _ = fmt.Fprintln(cmd.OutOrStdout(), "already landed")
					return nil
				}
				return noForest(issue)
			}
			change, err := readForestChange(cmd.Context(), issue, root)
			if err != nil {
				return err
			}
			land := landing{cmd: cmd, client: client, issue: issue, root: root, order: change.order, links: links, lines: newMemberLines(change.order.Members)}
			if route == landsOnMain {
				err = land.onMain()
			} else {
				err = land.pullRequests()
			}
			land.report(err)
			return err
		},
	}
}

// landing is one run of land, and what it did.
type landing struct {
	cmd    *cobra.Command
	client *api.Client
	issue  api.IssueDetail
	root   *workforest.Root
	order  workforest.Order
	links  *issueLinks
	lines  *memberLines
	// merged names each member's merged pull request or landed commit, in order.
	merged []string
	// landable counts the members holding commits or a pull request.
	landable int
	changed  bool
	linked   int
	worklog  string
	// rounds is each review-round document's record on the issue, read once.
	rounds []roundRecord
}

// report prints what the run did. A run that changed nothing and stopped on
// nothing prints `already landed`, or `nothing to land` where no member holds work.
func (l *landing) report(err error) {
	out := l.cmd.OutOrStdout()
	switch {
	case err == nil && !l.changed && l.landable == 0:
		_, _ = fmt.Fprintln(out, "nothing to land")
		return
	case err == nil && !l.changed:
		_, _ = fmt.Fprintln(out, "already landed")
		return
	}
	_, _ = fmt.Fprintf(out, "order  %s\n", orderLine(l.order))
	l.lines.write(out)
	if l.linked > 0 {
		_, _ = fmt.Fprintf(out, "linked %d landing(s) to %s\n", l.linked, l.worklog)
	}
}

// mergedBefore names each member merged before the one a landing stopped on.
func (l *landing) mergedBefore() string {
	if len(l.merged) == 0 {
		return "nothing merged before it"
	}
	return "merged before it: " + strings.Join(l.merged, ", ")
}

// linkLanding links a member's landing once, as ref.
func (l *landing) linkLanding(member, ref string) error {
	if l.links.landedIn(member) {
		return nil
	}
	if l.worklog == "" {
		worklog, err := l.links.target(l.issue)
		if err != nil {
			return err
		}
		l.worklog = worklog
	}
	if err := l.links.link(l.cmd, l.client, l.worklog, api.WorklogLinkLanding, ref, member); err != nil {
		return err
	}
	l.linked++
	l.changed = true
	return nil
}

// mergeStateReads is how many times land reads a merge state GitHub has not
// computed yet, mergeStateWait apart, before it stops on it.
var (
	mergeStateReads = 5
	mergeStateWait  = 2 * time.Second
)

// pullRequests merges each member's pull request in order.
func (l *landing) pullRequests() error {
	ctx := l.cmd.Context()
	heads := map[string]string{}
	var seen []string
	for _, member := range l.order.Members {
		branch, err := l.root.Branch(ctx, member)
		if err != nil {
			return err
		}
		repo := pullrequests.Repo{Dir: l.root.Dir(member)}
		found, err := repo.OnBranch(ctx, branch)
		if err != nil {
			return fmt.Errorf("%s: %w", member, err)
		}
		pr := memberPullRequest(found, branch, l.links)
		if pr == nil {
			ahead, err := l.root.Ahead(ctx, member)
			if err != nil {
				return err
			}
			if ahead > 0 {
				return fmt.Errorf("%s holds %d commit(s) and no pull request on %s; run slate issues push %d", member, ahead, branch, l.issue.Number)
			}
			l.lines.add(member, "no commits, so nothing to land")
			continue
		}
		seen = append(seen, pr.URL)
		l.landable++
		name := fmt.Sprintf("%s#%d", member, pr.Number)
		if pr.State == pullrequests.StateMerged {
			heads[member] = pr.HeadRefOid
			if err := l.linkLanding(member, landedRef(*pr)); err != nil {
				return err
			}
			l.lines.add(member, "%s  already merged", name)
			l.merged = append(l.merged, name)
			continue
		}
		if err := l.pinsFollowMerges(member, pr.HeadRefOid, heads); err != nil {
			return err
		}
		if err := l.requireRound(repo, member, name, *pr); err != nil {
			return err
		}
		settled, err := settledMergeState(ctx, repo, pr.Number)
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		if settled.MergeStateStatus != pullrequests.Clean {
			return fmt.Errorf("%s  %s  checks %s; %s", member, name, settled.MergeStateStatus, l.mergedBefore())
		}
		if err := repo.Merge(ctx, pr.Number, settled.HeadRefOid); err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		after, err := repo.View(ctx, pr.Number)
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		if after.State != pullrequests.StateMerged {
			return fmt.Errorf("%s reads %s after its merge, so nothing after it lands", name, after.State)
		}
		l.changed = true
		heads[member] = settled.HeadRefOid
		if err := l.linkLanding(member, landedRef(after)); err != nil {
			return err
		}
		l.lines.add(member, "%s  checks CLEAN  merged", name)
		l.merged = append(l.merged, name)
	}
	for _, ref := range l.links.refs(api.WorklogLinkPullRequest) {
		if !slices.Contains(seen, ref) {
			_, _ = fmt.Fprintf(l.cmd.ErrOrStderr(), "skipped %s: no member's open pull request on the forest's branch\n", ref)
		}
	}
	return nil
}

// requireRound refuses a pull request with no finished review round, where
// the issue's Lands: line asks for one. A round over the issue records itself
// as a review-round document naming the pull request, and a round on the bare
// pull request as a comment opening with reviewRoundMarker.
func (l *landing) requireRound(repo pullrequests.Repo, member, name string, pr pullrequests.PullRequest) error {
	if l.issue.Landing.Kind != landsAsPullRequestAndRound {
		return nil
	}
	named, err := l.roundDocumentNames(pr.URL)
	if err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	if named {
		return nil
	}
	number := pr.Number
	comments, err := repo.Comments(l.cmd.Context(), number)
	if err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	if slices.ContainsFunc(comments, func(body string) bool { return strings.HasPrefix(body, reviewRoundMarker) }) {
		return nil
	}
	return fmt.Errorf("%s  %s  no review round has finished on it, and %d lands through one; %s", member, name, l.issue.Number, l.mergedBefore())
}

// roundRecord is what land reads of a review-round document's fields: when the
// round finished, and each pull request it read.
type roundRecord struct {
	Finished     string             `json:"finished"`
	PullRequests []roundPullRequest `json:"pull_requests"`
}

// roundPullRequest is one pull request a round read, by its URL.
type roundPullRequest struct {
	URL string `json:"url"`
}

// roundDocumentNames reports whether a finished review-round document on the
// issue names the pull request at url. The issue's documents are read once.
func (l *landing) roundDocumentNames(url string) (bool, error) {
	if l.rounds == nil {
		list, err := l.client.ListDocuments(l.cmd.Context(), api.DocumentFilter{Record: strconv.Itoa(l.issue.Number)}, nil)
		if err != nil {
			return false, fmt.Errorf("reading %d's round documents: %w", l.issue.Number, handleAPIError(err))
		}
		l.rounds = []roundRecord{}
		for _, document := range list.Documents {
			if document.Kind != api.DocumentKindReviewRound || document.Latest.Fields == nil {
				continue
			}
			raw, err := json.Marshal(*document.Latest.Fields)
			if err != nil {
				return false, err
			}
			var record roundRecord
			if err := json.Unmarshal(raw, &record); err != nil {
				return false, fmt.Errorf("%s's fields do not read as a round: %w", document.Address, err)
			}
			l.rounds = append(l.rounds, record)
		}
	}
	for _, record := range l.rounds {
		if record.Finished != "" && slices.ContainsFunc(record.PullRequests, func(pr roundPullRequest) bool { return pr.URL == url }) {
			return true, nil
		}
	}
	return false, nil
}

// landedRef is what a merged pull request's landing links: its merge commit, else its URL.
func landedRef(pr pullrequests.PullRequest) string {
	if sha := pr.MergedAs(); sha != "" {
		return sha
	}
	return pr.URL
}

// settledMergeState reads a pull request until GitHub has computed its merge
// state, which it does lazily after the base branch moves.
func settledMergeState(ctx context.Context, repo pullrequests.Repo, number int) (pullrequests.PullRequest, error) {
	pr, err := repo.View(ctx, number)
	for read := 1; err == nil && pr.MergeStateStatus == pullrequests.Unknown && read < mergeStateReads; read++ {
		select {
		case <-ctx.Done():
			return pr, ctx.Err()
		case <-time.After(mergeStateWait):
		}
		pr, err = repo.View(ctx, number)
	}
	return pr, err
}

// pinsFollowMerges refuses a Go member whose go.mod, at head, requires a merged
// library's module at a commit whose module source differs from the head that
// merged. worktree forest push re-pins a requirement by the same test, so the
// pin this refuses is one the next push moves.
func (l *landing) pinsFollowMerges(member, head string, merged map[string]string) error {
	ctx := l.cmd.Context()
	for _, req := range l.order.Requirements {
		library, landed := merged[req.Sibling]
		if req.Member != member || path.Base(req.Manifest) != "go.mod" || !landed {
			continue
		}
		text, err := l.root.Git(ctx, member, "show", head+":"+req.Manifest)
		if err != nil {
			return err
		}
		version := requiredVersion(text, req.Module)
		if version == "" {
			continue
		}
		trails, pin, err := l.pinTrails(req, version, library)
		if err != nil {
			return err
		}
		if trails {
			return fmt.Errorf("%s pins %s at %s, behind %s's merge; run slate issues push %d", member, shownModule(req), pin, req.Sibling, l.issue.Number)
		}
	}
	return nil
}

// pinTrails reports whether version, as a go.mod requires req's module at it,
// names a commit whose source for the module differs from merged's: the
// module's own directory, less each module nested in it. A version git cannot
// name trails. pin is the version as a person reads it, its commit for a
// pseudo-version.
func (l *landing) pinTrails(req workforest.Requirement, version, merged string) (trails bool, pin string, err error) {
	ctx := l.cmd.Context()
	dir, nested, err := l.root.ModuleDir(ctx, req.Sibling, merged, req.Module)
	if err != nil {
		return false, "", err
	}
	pin = version
	var ref string
	if module.IsPseudoVersion(version) {
		if pin, err = module.PseudoVersionRev(version); err != nil {
			return false, "", fmt.Errorf("%s requires %s at %s: %w", req.Member, req.Module, version, err)
		}
		ref = pin + "^{commit}"
	} else {
		tag := strings.TrimSuffix(version, "+incompatible")
		if dir != "." {
			tag = dir + "/" + tag
		}
		ref = "refs/tags/" + tag + "^{commit}"
	}
	pinned, err := l.root.Git(ctx, req.Sibling, "rev-parse", "--verify", "--quiet", ref)
	if err != nil {
		return true, pin, nil
	}
	paths := []string{dir}
	for _, other := range nested {
		paths = append(paths, ":(exclude)"+other)
	}
	same, err := l.root.Same(ctx, req.Sibling, pinned, merged, paths...)
	return !same, pin, err
}

// requiredVersion is the version a go.mod requires module at, or empty.
func requiredVersion(goMod, modulePath string) string {
	file, err := modfile.ParseLax("go.mod", []byte(goMod), nil)
	if err != nil {
		return ""
	}
	for _, req := range file.Require {
		if req.Mod.Path == modulePath {
			return req.Mod.Version
		}
	}
	return ""
}

// shownModule is a module path from its library's repo name on, as slate/client
// for github.com/datapointchris/slate/client.
func shownModule(req workforest.Requirement) string {
	parts := strings.Split(req.Module, "/")
	if at := slices.Index(parts, req.Sibling); at >= 0 {
		return strings.Join(parts[at:], "/")
	}
	return req.Module
}

// memberHead is a member's head and origin's default branch, read before a
// landing that may remove its tree.
type memberHead struct {
	head, base string
	ahead      int
}

// onMain lands every member with worktree forest land, then reads from git
// which heads origin's default branches hold, and links each one.
func (l *landing) onMain() error {
	ctx := l.cmd.Context()
	before := map[string]memberHead{}
	for _, member := range l.order.Members {
		base, err := l.root.Base(ctx, member)
		if err != nil {
			return err
		}
		ahead, err := l.root.Ahead(ctx, member)
		if err != nil {
			return err
		}
		head, err := l.root.Head(ctx, member)
		if err != nil {
			return err
		}
		before[member] = memberHead{head: head, base: base, ahead: ahead}
		if ahead > 0 || l.links.landedIn(member) {
			l.landable++
		}
	}
	landErr := l.root.Land(ctx)
	for _, member := range l.order.Members {
		standing := before[member]
		switch {
		case standing.ahead == 0 && l.links.landedIn(member):
			l.lines.add(member, "already landed")
			l.merged = append(l.merged, member)
			continue
		case standing.ahead == 0:
			l.lines.add(member, "no commits, so nothing to land")
			continue
		}
		landed, err := l.root.Landed(ctx, member, standing.base, standing.head)
		if err != nil {
			return errors.Join(landErr, err)
		}
		if !landed && landErr != nil {
			break
		}
		if !landed {
			return fmt.Errorf("worktree forest land answered, and %s does not hold %s's head %.12s", standing.base, member, standing.head)
		}
		linkedBefore := l.links.landedIn(member)
		if err := l.linkLanding(member, standing.head); err != nil {
			return errors.Join(landErr, err)
		}
		if linkedBefore {
			l.lines.add(member, "already landed")
		} else {
			l.lines.add(member, "landed at %.12s", standing.head)
		}
		l.merged = append(l.merged, member)
	}
	if landErr != nil {
		var said *workforest.WorktreeError
		if errors.As(landErr, &said) {
			return fmt.Errorf("worktree forest land stopped; landed before it: %s\n%s", orNothing(l.merged), said.Said)
		}
		return landErr
	}
	return nil
}

func orNothing(names []string) string {
	if len(names) == 0 {
		return "nothing"
	}
	return strings.Join(names, ", ")
}
