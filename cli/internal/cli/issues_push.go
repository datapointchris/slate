package cli

import (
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
	return &cobra.Command{
		Use:   "push <issue>",
		Short: "Push each member of an issue's workforest and open or update its pull request",
		Long: "Runs `worktree forest push`, which pins each Go member to the branch heads\n" +
			"of the siblings it requires, then pushes every branch, libraries first. Then\n" +
			"each member holding commits gets one pull request on the forest's branch,\n" +
			"opened through gh where none is open. Its body is the issue's description,\n" +
			"a line naming each member's pull request, and a line naming each Claude Code\n" +
			"session that pushed it, which a fleet run's hand-off reads to know the pull\n" +
			"request as its own. An open pull request whose body differs gets the body.\n" +
			"Each pull request is linked to the issue's worklog.\n" +
			"\n" +
			"A second run changes nothing. A run that stops partway leaves what it did\n" +
			"linked, and the next run does the rest. A forest with no commits prints\n" +
			"`nothing to push`.",
		Example:     "  slate issues push 5288",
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
			if err := requireTrees(issue, root); err != nil {
				return err
			}
			return push(cmd, client, issue, root)
		},
	}
}

// memberChange is one member holding commits, and its open pull request on the forest's branch.
type memberChange struct {
	member, branch string
	repo           pullrequests.Repo
	subjects       []string
	number         int
	url, body      string
	opened         bool
}

func (m memberChange) name() string { return m.member + "#" + strconv.Itoa(m.number) }

func push(cmd *cobra.Command, client *api.Client, issue api.IssueDetail, root *workforest.Root) error {
	ctx := cmd.Context()
	members := standingMembers(root)
	var changes []*memberChange
	for _, member := range members {
		ahead, err := root.Ahead(ctx, member)
		if err != nil {
			return err
		}
		if ahead == 0 {
			continue
		}
		branch, err := root.Branch(ctx, member)
		if err != nil {
			return err
		}
		subjects, err := root.Subjects(ctx, member)
		if err != nil {
			return err
		}
		changes = append(changes, &memberChange{member: member, branch: branch, repo: pullrequests.Repo{Dir: root.Dir(member)}, subjects: subjects})
	}
	if len(changes) == 0 {
		_, _ = fmt.Fprintln(cmd.OutOrStdout(), "nothing to push")
		return nil
	}
	pushed, err := root.Push(ctx)
	if err != nil {
		return pushRefusal(pushed, err)
	}
	links, err := readIssueLinks(cmd, client, issue)
	if err != nil {
		return err
	}
	worklog, err := links.target(issue)
	if err != nil {
		return err
	}
	for _, change := range changes {
		found, err := change.repo.OnBranch(ctx, change.branch)
		if err != nil {
			return fmt.Errorf("%s: %w", change.member, err)
		}
		for _, pr := range found {
			if pr.State == pullrequests.StateOpen && pr.HeadRefName == change.branch {
				change.number, change.url, change.body = pr.Number, pr.URL, pr.Body
				break
			}
		}
	}
	session := os.Getenv(claudeCodeSessionEnv)
	linked := 0
	for _, change := range changes {
		if change.url != "" {
			continue
		}
		body := pullRequestBody(issue, change, changes, sessionMarkers("", session))
		url, err := change.repo.Create(ctx, change.branch, pullRequestTitle(issue, change.subjects), body)
		if err != nil {
			return fmt.Errorf("%s: %w", change.member, err)
		}
		change.url, change.body, change.opened = url, body, true
		if change.number, err = pullRequestNumber(url); err != nil {
			return err
		}
		if err := links.link(cmd, client, worklog, api.WorklogLinkPullRequest, url, change.member); err != nil {
			return err
		}
		linked++
	}
	lines := newMemberLines(members)
	for _, change := range changes {
		want := pullRequestBody(issue, change, changes, sessionMarkers(change.body, session))
		current := sameBody(change.body, want)
		if !current {
			if err := change.repo.EditBody(ctx, change.number, want); err != nil {
				return fmt.Errorf("%s: %w", change.name(), err)
			}
		}
		if !links.holds(api.WorklogLinkPullRequest, change.url) {
			if err := links.link(cmd, client, worklog, api.WorklogLinkPullRequest, change.url, change.member); err != nil {
				return err
			}
			linked++
		}
		did := change.name() + " unchanged"
		switch {
		case change.opened:
			did = "opened " + change.name()
		case !current:
			did = "updated " + change.name() + "'s body"
		}
		pins := ""
		if pin := pushed.Pinned[change.member]; pin != "" {
			pins = "pinned " + pin + ", "
		}
		lines.add(change.member, "%spushed %s, %s", pins, change.branch, did)
	}
	for _, member := range members {
		if !slices.ContainsFunc(changes, func(c *memberChange) bool { return c.member == member }) {
			lines.add(member, "no commits, so no pull request")
		}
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
	reason, _, _ := strings.Cut(strings.TrimSpace(pushed.Said), "\n")
	if outOfReach(pushed.Said) {
		reason = "not in this run's reach; the coordinator declares it and dispatches again"
	}
	return fmt.Errorf("%s; %s refused: %s", before, pushed.Refused, reason)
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
// fleet's daemon passes a run's hand-off on a pull request whose body holds its
// session id, and GitHub shows every pull request as the person's.
var sessionMarkerLine = regexp.MustCompile(`(?m)^Opened by Claude Code session (\S+)\.$`)

func sessionMarker(session string) string { return "Opened by Claude Code session " + session + "." }

// sessionMarkers is each session a body names, then session where it names it not.
func sessionMarkers(body, session string) []string {
	var sessions []string
	for _, found := range sessionMarkerLine.FindAllStringSubmatch(body, -1) {
		if !slices.Contains(sessions, found[1]) {
			sessions = append(sessions, found[1])
		}
	}
	if session != "" && !slices.Contains(sessions, session) {
		sessions = append(sessions, session)
	}
	return sessions
}

// pullRequestBody is a member's pull request body: the issue's description, a
// line for each member's pull request where the change spans several, and the
// line naming each session that pushed it.
func pullRequestBody(issue api.IssueDetail, change *memberChange, changes []*memberChange, sessions []string) string {
	var body strings.Builder
	if issue.Description != nil && strings.TrimSpace(*issue.Description) != "" {
		body.WriteString(strings.TrimSpace(*issue.Description))
	} else {
		body.WriteString(issue.Title)
	}
	body.WriteString("\n")
	if len(changes) > 1 {
		names := make([]string, len(changes))
		for i, c := range changes {
			names[i] = c.member
		}
		fmt.Fprintf(&body, "\nThis pull request carries the %s part of one change across %s:\n\n", change.member, joinedWithAnd(names))
		for _, c := range changes {
			switch {
			case c == change:
				fmt.Fprintf(&body, "- %s: this pull request\n", c.member)
			case c.url != "":
				fmt.Fprintf(&body, "- %s: %s\n", c.member, c.url)
			}
		}
	}
	if len(sessions) > 0 {
		body.WriteString("\n")
		for _, session := range sessions {
			body.WriteString(sessionMarker(session) + "\n")
		}
	}
	return body.String()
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
// else chore. The merge commit takes the title, so a release reads it.
func pullRequestTitle(issue api.IssueDetail, subjects []string) string {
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
	return kind + ": " + lowerFirstWord(issue.Title)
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
