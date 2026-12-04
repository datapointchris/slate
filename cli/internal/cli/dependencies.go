package cli

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

func newDependenciesCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:        "dependencies",
		SuggestFor: []string{"deps", "dependency"},
		Short:      "Record what an issue or an initiative waits on, and draw the trees the edges make",
		Long: "An issue that depends on another through a start edge, the default, cannot\n" +
			"start until that one closes, and is not ready while it is unclosed. The issue\n" +
			"it waits on sorts just ahead of it when that is earlier, whatever the edge holds.\n" +
			"\n" +
			"With --holds merge the edge holds only the issue's merge. The issue stays\n" +
			"ready, and its read names the hold in merge_held_by until the other closes.\n" +
			"\n" +
			"An initiative waits on an initiative or an issue. While that record is open,\n" +
			"every unclosed issue in the waiting initiative is blocked. A someday\n" +
			"initiative counts as open.",
		Example: "  slate dependencies add 412 --depends-on 411                412 cannot start until 411 closes\n" +
			"  slate dependencies add 412 --depends-on 411 --holds merge  412 starts now and merges once 411 closes\n" +
			"  slate dependencies add 520 --depends-on 498                initiative 520 starts once 498 closes\n" +
			"  slate dependencies tree 412                                the tree 412 sits in\n" +
			"  slate dependencies tree 412 --invert                       what waits on 412\n" +
			"  slate dependencies tree                                    every tree with work left in it",
	})
	goclikit.WithRecoveryHints(cmd, issueHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading,
		goclikit.WithRecoveryHints(newDependenciesTreeCommand(), issueHints...),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		goclikit.WithRecoveryHints(newDependenciesAddCommand(), issueHints...),
		goclikit.WithRecoveryHints(newDependenciesRemoveCommand(), issueHints...),
	)...)
	return cmd
}

func newDependenciesAddCommand() *cobra.Command {
	var (
		dependsOn string
		holds     string
		asJSON    bool
	)
	cmd := &cobra.Command{
		Use:   "add <issue or initiative> --depends-on <record> [--holds start|merge]",
		Short: "Record that an issue or an initiative waits on another record",
		Long: "An issue waits on an issue. An initiative waits on an initiative or an issue,\n" +
			"and every unclosed issue in it is blocked while that record is open.\n" +
			"\n" +
			"--holds says what an issue's edge holds until the other issue closes. start,\n" +
			"the default, keeps the issue out of the ready queue. merge lets its build\n" +
			"start at once, and holds only the merge of its pull request. Use merge where\n" +
			"the work builds against what exists and only its merge or switch must follow.\n" +
			"An initiative's wait holds every issue in it, so it takes only start.\n" +
			"\n" +
			"An edge that would leave a record waiting on itself is refused, and the\n" +
			"refusal prints the loop. A loop may run through dependencies, parents and\n" +
			"initiatives' waits. An initiative waits on its unclosed issues, and each of\n" +
			"them on what the initiative waits on, so an initiative waiting on one of its\n" +
			"own issues is such a loop.",
		Example: "  slate dependencies add 412 --depends-on 411\n" +
			"  slate dependencies add 412 --depends-on 411 --holds merge\n" +
			"  slate dependencies add 520 --depends-on 498",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			if dependsOn == "" {
				return goclikit.UsageError(errors.New("--depends-on is required"))
			}
			if !slices.Contains(api.DependencyHolds, holds) {
				return goclikit.UsageError(fmt.Errorf("unknown --holds %q — one of: %s", holds, strings.Join(api.DependencyHolds, ", ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.AddDependency(ctx, args[0], dependsOn, holds, issueZone())
					return err
				})
			}
			written, err := client.AddDependency(cmd.Context(), args[0], dependsOn, holds, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if err := honoredHoldsWrite(holds, written); err != nil {
				return err
			}
			number, name, waitsOn := dependencyWaiter(written)
			return reportWrite(cmd, false, written, written.WriteEffects, fmt.Sprintf("#%d %s now waits on %s", number, name, strings.Join(waitsOn, ", ")))
		},
	}
	cmd.Flags().StringVar(&dependsOn, "depends-on", "", "Record it waits on: an issue, or for an initiative an initiative or an issue (required)")
	cmd.Flags().StringVar(&holds, "holds", api.HoldsStart, "What an issue's edge holds until the other closes: "+strings.Join(api.DependencyHolds, ", "))
	withFlagValues(cmd, "holds", api.DependencyHolds...)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newDependenciesRemoveCommand() *cobra.Command {
	var (
		dependsOn string
		asJSON    bool
	)
	cmd := &cobra.Command{
		Use:   "remove <issue or initiative> --depends-on <record>",
		Short: "Remove the edge between an issue or an initiative and a record it waits on",
		Long: "Adding the edge back restores it, so this asks nothing first. The record it\n" +
			"leaves is printed with what it still waits on.",
		Example:     "  slate dependencies remove 412 --depends-on 411\n  slate dependencies remove 520 --depends-on 498",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			if dependsOn == "" {
				return goclikit.UsageError(errors.New("--depends-on is required"))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.RemoveDependency(ctx, args[0], dependsOn, issueZone())
					return err
				})
			}
			written, err := client.RemoveDependency(cmd.Context(), args[0], dependsOn, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			number, name, waitsOn := dependencyWaiter(written)
			summary := fmt.Sprintf("#%d %s no longer waits on %s", number, name, issueRefLabel(dependsOn))
			if len(waitsOn) > 0 {
				summary += ", and still waits on " + strings.Join(waitsOn, ", ")
			}
			return reportWrite(cmd, false, written, written.WriteEffects, summary)
		},
	}
	cmd.Flags().StringVar(&dependsOn, "depends-on", "", "Record it no longer waits on (required)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// dependencyWaiter is the number and title of the issue or initiative an edge
// was written from, and what it waits on now.
func dependencyWaiter(written api.DependencyWritten) (int, string, []string) {
	if initiative := written.Initiative; initiative != nil {
		return initiative.Number, initiative.Name, summaryNumbers(initiative.DependsOn)
	}
	if issue := written.Issue; issue != nil {
		numbers := make([]string, 0, len(issue.DependsOn))
		for _, dependency := range issue.DependsOn {
			numbers = append(numbers, "#"+strconv.Itoa(dependency.Number)+holdsNote(dependency))
		}
		return issue.Number, issue.Title, numbers
	}
	return 0, "", nil
}

// honoredHoldsWrite refuses a merge edge answered without one, as an API from
// before merge edges drops --holds and writes a start edge. The API sends no
// holds on any edge then, and otherwise refuses the write or answers the edge.
func honoredHoldsWrite(holds string, written api.DependencyWritten) error {
	if holds != api.HoldsMerge {
		return nil
	}
	if issue := written.Issue; issue != nil && slices.ContainsFunc(issue.DependsOn, api.HoldsOnlyMerge) {
		return nil
	}
	number, _, _ := dependencyWaiter(written)
	return fmt.Errorf("the API ignored --holds: #%d was written holding its start, so it predates merge edges", number)
}

// holdsNote marks an edge that holds only its dependent's merge, and is empty
// for one that holds its start.
func holdsNote(edge api.IssueDependencySummary) string {
	if api.HoldsOnlyMerge(edge) {
		return " (merge only)"
	}
	return ""
}

func summaryNumbers(summaries []api.RecordSummary) []string {
	numbers := make([]string, 0, len(summaries))
	for _, summary := range summaries {
		numbers = append(numbers, "#"+strconv.Itoa(summary.Number))
	}
	return numbers
}
