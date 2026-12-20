package cli

import (
	"fmt"
	"os/exec"
	"strconv"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/pullrequests"
)

func newIssuesReviewCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "review <issue>",
		Short: "Ask fleet for one review round over every member's open pull request on the forest's branch",
		Long: "Finds each member's open pull request on the forest's branch, prints them, and\n" +
			"runs `fleet agents pr-review dispatch --issue <issue>`, which waits for the\n" +
			"round as that command does. fleet's daemon reads the same pull requests from\n" +
			"the links `push` made, runs one round over all of them, and records it as the\n" +
			"issue's round-<k> document of kind review-round. Each pull request gets a\n" +
			"review holding its own repo's findings, and `land` merges a pull request that\n" +
			"a finished round document names.\n" +
			"\n" +
			"A queued worker asks for its round through its run's hand-off instead. With no\n" +
			"open pull request it exits 1 and names `push`.",
		Example:     "  slate issues review 5308",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			issue, err := forestIssue(cmd, client, args[0])
			if err != nil {
				return err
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
				return noForest(issue)
			}
			ctx := cmd.Context()
			lines := newMemberLines(root.Names())
			for _, member := range root.Names() {
				branch, err := root.Branch(ctx, member)
				if err != nil {
					return err
				}
				found, err := pullrequests.Repo{Dir: root.Dir(member)}.OnBranch(ctx, branch)
				if err != nil {
					return fmt.Errorf("%s: %w", member, err)
				}
				if pr := memberPullRequest(found, branch, links); pr != nil && pr.State == pullrequests.StateOpen {
					lines.add(member, "%s#%d  %s", member, pr.Number, pr.URL)
				}
			}
			if len(lines.lines) == 0 {
				return fmt.Errorf("%d has no open pull request; run slate issues push %d", issue.Number, issue.Number)
			}
			lines.write(cmd.OutOrStdout())
			dispatch := []string{"agents", "pr-review", "dispatch", "--issue", strconv.Itoa(issue.Number)}
			if worklog, err := links.target(issue); err == nil {
				dispatch = append(dispatch, "--worklog", worklog)
			}
			fleet := exec.CommandContext(ctx, "fleet", dispatch...)
			fleet.Stdout, fleet.Stderr = cmd.OutOrStdout(), cmd.ErrOrStderr()
			if err := fleet.Run(); err != nil {
				return fmt.Errorf("fleet %v: %w", dispatch, err)
			}
			return nil
		},
	}
}
