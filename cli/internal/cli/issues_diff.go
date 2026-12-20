package cli

import (
	"fmt"

	"github.com/spf13/cobra"
)

func newIssuesDiffCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "diff <issue>",
		Short: "Print one diff across every member of an issue's workforest",
		Long: "Prints each member's commits past origin's default branch as one diff, in\n" +
			"the forest's order, each path named from the root as <repo>/<path>. It is\n" +
			"what `push` opens as pull requests, so uncommitted edits are left out. A\n" +
			"forest whose members hold no commit prints nothing.",
		Example:     "  slate issues diff 5288\n  slate issues diff 5288 | delta",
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
			root, err := issueForest(issue)
			if err != nil {
				return err
			}
			if root == nil {
				return noForest(issue)
			}
			for _, member := range changeMembers(issue, root) {
				if !root.Has(member) {
					_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "Warning: %s has no tree in %s; run slate issues start %d\n", member, root.Path, issue.Number)
					continue
				}
				if err := root.Diff(cmd.Context(), member, cmd.OutOrStdout()); err != nil {
					return err
				}
			}
			return nil
		},
	}
}
