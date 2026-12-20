package cli

import (
	"github.com/spf13/cobra"
)

func newIssuesDiffCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "diff <issue>",
		Short: "Print one diff across every member of an issue's workforest",
		Long: "Prints each member's commits past origin's default branch as one diff, in\n" +
			"`worktree forest order`'s order, each path named from the root as\n" +
			"<repo>/<path>. It is what `push` opens as pull requests, so uncommitted edits\n" +
			"are left out. A forest whose members hold no commit prints nothing.",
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
			change, err := readForestChange(cmd.Context(), issue, root)
			if err != nil {
				return err
			}
			for _, member := range change.order.Members {
				if err := root.Diff(cmd.Context(), member, cmd.OutOrStdout()); err != nil {
					return err
				}
			}
			return nil
		},
	}
}
