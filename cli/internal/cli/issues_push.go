package cli

import (
	"errors"
	"fmt"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/pullrequests"
	"github.com/datapointchris/slate/cli/internal/workforest"
)

func newIssuesPushCommand() *cobra.Command {
	var draft bool
	var bodyFile string
	cmd := &cobra.Command{
		Use:   "push <issue>",
		Short: "Push each member of an issue's workforest and open or update its pull request",
		Long: "Runs `worktree forest push`, which pins and pushes each member as\n" +
			"`worktree forest push --help` says, libraries first. Then each member holding\n" +
			"commits gets one pull request on the forest's branch, opened through gh where\n" +
			"the issue links none. Its body opens with the file --body-file names, else\n" +
			"with the issue's description. Then come a line for each member's pull request\n" +
			"where more than one member holds commits, and a line naming each Claude Code\n" +
			"session that pushed it. A later run rewrites only the member lines, and adds\n" +
			"this session's line where the body lacks it, so what a session wrote in the\n" +
			"body stays. A member whose linked pull request has merged opens no other.\n" +
			"Each pull request is linked to the issue's worklog.\n" +
			"--draft opens each new pull request as a draft. `gh pr ready` marks it ready.\n" +
			"\n" +
			"A body becomes the merge commit, so it cites only what the repo carries.\n" +
			"Without --body-file, push refuses to open a pull request whose body would be\n" +
			"a description holding a record's number, and names each number it found.\n" +
			"The branches are pushed by then, so a run with --body-file does the rest.\n" +
			"\n" +
			"A second run changes nothing. A run that stops partway leaves what it did\n" +
			"linked, and the next run does the rest. A forest with no commits prints\n" +
			"`nothing to push`.",
		Example:     "  slate issues push 5288\n  slate issues push 5288 --draft --body-file body.md",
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
			root, err := issueForest(issue)
			if err != nil {
				return err
			}
			if root == nil {
				return noForest(issue)
			}
			change, err := readForestChange(cmd.Context(), issue, root)
			if err != nil {
				return err
			}
			opening, err := readOpeningBody(bodyFile)
			if err != nil {
				return err
			}
			return push(cmd, client, issue, change, draft, opening)
		},
	}
	cmd.Flags().BoolVar(&draft, "draft", false, "open each new pull request as a draft")
	cmd.Flags().StringVar(&bodyFile, "body-file", "", "open each new pull request's body with this file, in place of the issue's description")
	return cmd
}

// readOpeningBody is the text that --body-file names, or empty where it names none.
func readOpeningBody(path string) (string, error) {
	if path == "" {
		return "", nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("--body-file: %w", err)
	}
	opening := strings.TrimSpace(string(data))
	if opening == "" {
		return "", fmt.Errorf("--body-file %s is empty; write the body each new pull request opens with", path)
	}
	return opening, nil
}

// recordNumbersInDescription is each number in the issue's description that
// reads as a record's, in the order it appears. A body becomes the merge
// commit, and a record's number resolves for nobody who clones the repo.
func recordNumbersInDescription(issue carriedIssue) []string {
	if issue.Spec.Description == nil {
		return nil
	}
	text := *issue.Spec.Description
	var found []string
	for _, match := range numberInProse.FindAllStringIndex(text, -1) {
		number := text[match[0]:match[1]]
		if insideALargerValue(text, match[0], match[1]) || slices.Contains(found, number) {
			continue
		}
		found = append(found, number)
	}
	return found
}

// memberChange is one member of the change, and the pull request carrying its part.
type memberChange struct {
	member, branch string
	repo           pullrequests.Repo
	subjects       []string
	ahead          int
	number         int
	url, body      string
	merged, opened bool
}

func (m memberChange) name() string { return m.member + "#" + strconv.Itoa(m.number) }

func push(cmd *cobra.Command, client *api.Client, issue carriedIssue, change forestChange, draft bool, opening string) error {
	ctx := cmd.Context()
	root, members := change.root, change.order.Members
	var all []*memberChange
	for _, member := range members {
		ahead, err := root.Ahead(ctx, member)
		if err != nil {
			return err
		}
		branch, err := root.Branch(ctx, member)
		if err != nil {
			return err
		}
		subjects, err := root.Subjects(ctx, member)
		if err != nil {
			return err
		}
		all = append(all, &memberChange{member: member, branch: branch, repo: pullrequests.Repo{Dir: root.Dir(member)}, subjects: subjects, ahead: ahead})
	}
	if !slices.ContainsFunc(all, func(c *memberChange) bool { return c.ahead > 0 }) {
		_, _ = fmt.Fprintln(cmd.OutOrStdout(), "nothing to push")
		return nil
	}
	pushed, err := root.Push(ctx, members)
	if err != nil {
		return pushRefusal(pushed, err)
	}
	if pushed.Refused != "" {
		return fmt.Errorf("worktree forest push answered, and origin does not hold %s's branch at its head", pushed.Refused)
	}
	links, err := readIssueLinks(cmd, client, issue)
	if err != nil {
		return err
	}
	worklog, err := links.target(issue)
	if err != nil {
		return err
	}
	var carried []*memberChange
	for _, c := range all {
		found, err := c.repo.OnBranch(ctx, c.branch)
		if err != nil {
			return fmt.Errorf("%s: %w", c.member, err)
		}
		if pr := memberPullRequest(found, c.branch, links); pr != nil {
			c.number, c.url, c.body, c.merged = pr.Number, pr.URL, pr.Body, pr.State == pullrequests.StateMerged
		}
		if c.ahead > 0 || c.url != "" {
			carried = append(carried, c)
		}
	}
	if numbers := recordNumbersInDescription(issue); opening == "" && len(numbers) > 0 &&
		slices.ContainsFunc(carried, func(c *memberChange) bool { return c.url == "" }) {
		return fmt.Errorf("the issue's description cites %s, and a pull request body becomes the merge commit, "+
			"which cites only what the repo carries; the branches are pushed, so write the body to a file "+
			"and run again with --body-file <file>", strings.Join(numbers, ", "))
	}
	session := os.Getenv(claudeCodeSessionEnv)
	linked := 0
	for _, c := range carried {
		if c.url != "" {
			continue
		}
		body := pullRequestBody(issue, opening, memberBlock(c, carried), session)
		url, err := c.repo.Create(ctx, c.branch, pullRequestTitle(issue, c.subjects), body, draft)
		if err != nil {
			return fmt.Errorf("%s: %w", c.member, err)
		}
		c.url, c.body, c.opened = url, body, true
		if c.number, err = pullRequestNumber(url); err != nil {
			return err
		}
		if err := links.link(cmd, client, worklog, api.WorklogLinkPullRequest, url, c.member); err != nil {
			return err
		}
		linked++
	}
	lines := newMemberLines(members)
	for _, c := range all {
		switch {
		case c.url == "":
			lines.add(c.member, "no commits, so no pull request")
			continue
		case c.merged:
			lines.add(c.member, "%s merged, so nothing to open", c.name())
			continue
		}
		want := updatedPullRequestBody(c.body, memberBlock(c, carried), session)
		current := sameBody(c.body, want)
		if !current {
			if err := c.repo.EditBody(ctx, c.number, want); err != nil {
				return fmt.Errorf("%s: %w", c.name(), err)
			}
		}
		if !links.holds(api.WorklogLinkPullRequest, c.url) {
			if err := links.link(cmd, client, worklog, api.WorklogLinkPullRequest, c.url, c.member); err != nil {
				return err
			}
			linked++
		}
		did := c.name() + " unchanged"
		switch {
		case c.opened:
			did = "opened " + c.name()
		case !current:
			did = "updated " + c.name() + "'s body"
		}
		lines.add(c.member, "pushed %s, %s", c.branch, did)
	}
	lines.write(cmd.OutOrStdout())
	if linked > 0 {
		_, _ = fmt.Fprintf(cmd.OutOrStdout(), "linked %d pull request(s) to %s\n", linked, worklog)
	}
	return nil
}

// pushRefusal names what pushed and the member whose push git refused. A
// 403 is a repo outside the run's reach, which only its coordinator widens.
func pushRefusal(pushed workforest.Pushed, err error) error {
	if pushed.Refused == "" {
		return err
	}
	before := "nothing pushed"
	if len(pushed.Members) > 0 {
		before = strings.Join(pushed.Members, ", ") + " pushed"
	}
	said := err.Error()
	var refused *workforest.WorktreeError
	if errors.As(err, &refused) {
		said = refused.Said
	}
	if outOfReach(said) {
		return fmt.Errorf("%s; %s refused: not in this run's reach; the coordinator declares it and dispatches again", before, pushed.Refused)
	}
	return fmt.Errorf("%s; %s refused:\n%s", before, pushed.Refused, said)
}

func outOfReach(said string) bool {
	return strings.Contains(said, "error: 403") || strings.Contains(said, " 403 ") ||
		(strings.Contains(said, "Permission to") && strings.Contains(said, "denied"))
}

var pullRequestPath = regexp.MustCompile(`/pull/(\d+)$`)

func pullRequestNumber(url string) (int, error) {
	found := pullRequestPath.FindStringSubmatch(strings.TrimRight(url, "/"))
	if found == nil {
		return 0, fmt.Errorf("gh pr create answered %q, which names no pull request number", url)
	}
	return strconv.Atoi(found[1])
}

// sessionMarkerLine is the line naming a session that pushed a pull request.
// fleet's ownPullRequest, in runqueue/routes/run_handoffs.go, looks for the run's
// session id in the body.
var sessionMarkerLine = regexp.MustCompile(`(?m)^Opened by Claude Code session (\S+)\.$`)

func sessionMarker(session string) string { return "Opened by Claude Code session " + session + "." }

// memberBlockLead opens the lines naming each member's pull request, which
// push writes and rewrites, and no other line of a body.
const memberBlockLead = "This pull request carries the "

// memberBlock is the lines naming each member's pull request, where more than
// one member carries the change, else empty.
func memberBlock(change *memberChange, carried []*memberChange) string {
	if len(carried) < 2 {
		return ""
	}
	names := make([]string, len(carried))
	for i, c := range carried {
		names[i] = c.member
	}
	var block strings.Builder
	fmt.Fprintf(&block, "%s%s part of one change across %s:\n\n", memberBlockLead, change.member, joinedWithAnd(names))
	for _, c := range carried {
		switch {
		case c == change:
			fmt.Fprintf(&block, "- %s: this pull request\n", c.member)
		case c.url != "":
			fmt.Fprintf(&block, "- %s: %s\n", c.member, c.url)
		}
	}
	return block.String()
}

// pullRequestBody is the body a member's pull request opens with: opening, else
// the issue's description, then the member block, and the line naming this session.
func pullRequestBody(issue carriedIssue, opening, block, session string) string {
	var body strings.Builder
	switch {
	case opening != "":
		body.WriteString(opening)
	case issue.Spec.Description != nil && strings.TrimSpace(*issue.Spec.Description) != "":
		body.WriteString(strings.TrimSpace(*issue.Spec.Description))
	default:
		body.WriteString(issue.Spec.Title)
	}
	body.WriteString("\n")
	if block != "" {
		body.WriteString("\n" + block)
	}
	if session != "" {
		body.WriteString("\n" + sessionMarker(session) + "\n")
	}
	return body.String()
}

// updatedPullRequestBody is have with its member block replaced by block, and
// this session's line added where have lacks it. Every other line stays as
// have holds it, so what a session wrote in the body survives a push.
func updatedPullRequestBody(have, block, session string) string {
	lines := strings.Split(strings.TrimRight(strings.ReplaceAll(have, "\r\n", "\n"), "\n"), "\n")
	var blockLines []string
	if block != "" {
		blockLines = strings.Split(strings.TrimRight(block, "\n"), "\n")
	}
	start, end := memberBlockAt(lines)
	switch {
	case start >= 0 && block == "" && start > 0 && end < len(lines) && lines[start-1] == "" && lines[end] == "":
		lines = slices.Concat(lines[:start], lines[end+1:])
	case start >= 0:
		lines = slices.Concat(lines[:start], blockLines, lines[end:])
	case block != "":
		at := slices.IndexFunc(lines, sessionMarkerLine.MatchString)
		if at < 0 {
			lines = slices.Concat(lines, []string{""}, blockLines)
		} else {
			lines = slices.Concat(lines[:at], blockLines, []string{""}, lines[at:])
		}
	}
	if session != "" && !slices.Contains(lines, sessionMarker(session)) {
		if last := len(lines) - 1; last < 0 || !sessionMarkerLine.MatchString(lines[last]) {
			lines = append(lines, "")
		}
		lines = append(lines, sessionMarker(session))
	}
	return strings.Join(lines, "\n") + "\n"
}

// memberBlockAt is where a body's member block starts, and the line after its
// last member line, or -1 where the body holds none.
func memberBlockAt(lines []string) (start, end int) {
	start = slices.IndexFunc(lines, func(line string) bool {
		return strings.HasPrefix(line, memberBlockLead) && strings.HasSuffix(line, ":")
	})
	if start < 0 {
		return -1, -1
	}
	end = start + 1
	next := end
	for next < len(lines) && lines[next] == "" {
		next++
	}
	for next < len(lines) && strings.HasPrefix(lines[next], "- ") {
		next++
		end = next
	}
	return start, end
}

func joinedWithAnd(names []string) string {
	if len(names) < 3 {
		return strings.Join(names, " and ")
	}
	return strings.Join(names[:len(names)-1], ", ") + ", and " + names[len(names)-1]
}

// sameBody compares two bodies as GitHub keeps them, which may end a line with \r\n.
func sameBody(have, want string) bool {
	normal := func(s string) string { return strings.TrimSpace(strings.ReplaceAll(s, "\r\n", "\n")) }
	return normal(have) == normal(want)
}

var conventionalSubject = regexp.MustCompile(`^([a-z]+)(\([^)]*\))?!?: `)

// pullRequestTitle is the issue's title under a conventional type: feat where
// a member's commit is one, else fix where one is, else its first commit's,
// else chore.
func pullRequestTitle(issue carriedIssue, subjects []string) string {
	kind := ""
	for _, subject := range subjects {
		found := conventionalSubject.FindStringSubmatch(subject)
		if found == nil {
			continue
		}
		switch {
		case found[1] == "feat":
			kind = "feat"
		case found[1] == "fix" && kind != "feat":
			kind = "fix"
		case kind == "":
			kind = found[1]
		}
	}
	if kind == "" {
		kind = "chore"
	}
	return kind + ": " + lowerFirstWord(issue.Spec.Title)
}

// lowerFirstWord lowercases a title's first letter where the word is not an
// acronym, so "Fleet derives" reads "fleet derives" and "OIDC tokens" stays.
func lowerFirstWord(title string) string {
	first, size := utf8.DecodeRuneInString(title)
	second, _ := utf8.DecodeRuneInString(title[size:])
	if unicode.IsUpper(first) && !unicode.IsUpper(second) {
		return string(unicode.ToLower(first)) + title[size:]
	}
	return title
}
