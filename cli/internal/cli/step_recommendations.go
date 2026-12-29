package cli

import (
	"context"
	"fmt"
	"io"
	"slices"
	"strings"
	"text/tabwriter"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

func newInitiativesStepsCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "steps <initiative>",
		Short: "Show what each planning step's review caught on initiatives like this one",
		Long: "Prints a row for each planning step:\n" +
			"\n" +
			"  PLANNED    whether this initiative plans the step\n" +
			"  STEP COST  what its worklogs at the whole step spent, the review among it\n" +
			"  CAUGHT     its own review's points kept, accepted or changed, of all it gave\n" +
			"  HISTORY    the points that the step's review gave on the initiatives nearest\n" +
			"             this one in issues and repos, kept and rejected\n" +
			"\n" +
			"With too few outcomes like it, HISTORY says so. The rule that the deployment\n" +
			"names decides which steps run, and history changes nothing.",
		Example:     "  slate initiatives steps 24\n  slate initiatives steps \"Ship the tracker\" --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if selectsFields(cmd) {
				return printSelectedAnswer(cmd, func(ctx context.Context) error {
					_, err := client.GetInitiativeSteps(ctx, args[0])
					return err
				})
			}
			steps, err := client.GetInitiativeSteps(cmd.Context(), args[0])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), steps)
			}
			printInitiativeSteps(cmd.OutOrStdout(), steps)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the steps as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

func printInitiativeSteps(out io.Writer, steps api.InitiativeStepRecommendations) {
	_, _ = fmt.Fprintf(out, "#%d %s: %d %s, %d %s\n", steps.Number, steps.Title,
		steps.Issues, plural(steps.Issues, "issue", "issues"), steps.Repos, plural(steps.Repos, "repo", "repos"))
	printRule(out, steps.Rule)
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  STEP\tPLANNED\tSTEP COST\tCAUGHT\tHISTORY")
	for _, step := range steps.Steps {
		planned := "no"
		if step.Planned {
			planned = "yes"
		}
		cost, caught := "", ""
		if step.Cost != nil {
			cost = amount(*step.Cost)
		}
		if step.Outcome != nil {
			caught = fmt.Sprintf("%d of %d", step.Outcome.Caught, step.Outcome.Caught+step.Outcome.Rejected)
		}
		_, _ = fmt.Fprintf(tw, "  %s\t%s\t%s\t%s\t%s\n", step.Step, planned, cost, caught, step.Note)
	}
	_ = tw.Flush()
}

func printRule(out io.Writer, rule api.RuleInForce) {
	if rule.Statement == nil {
		_, _ = fmt.Fprintln(out, "Rule: none named, because SLATE_STEP_RULE is unset. The history below changes nothing.")
		return
	}
	_, _ = fmt.Fprintf(out, "Rule: %s. It decides, and the history below changes nothing.\n", strings.TrimSuffix(*rule.Statement, "."))
}

func newInitiativesStepOutcomeCommand() *cobra.Command {
	var (
		asJSON                      bool
		step                        string
		accepted, changed, rejected int
	)
	cmd := &cobra.Command{
		Use:   "step-outcome <initiative>",
		Short: "Record how many of a planning step's review points were accepted, changed and rejected",
		Long: "Records what the step's review caught: its points accepted and changed. Its\n" +
			"cost comes from the initiative's worklogs at that step. A later record for\n" +
			"the same step replaces this one. slate initiatives steps reads them all.",
		Example:     "  slate initiatives step-outcome 24 --step design --accepted 31 --changed 11 --rejected 6",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			if !slices.Contains(api.InitiativeReviewedSteps, step) {
				return goclikit.UsageError(fmt.Errorf("unknown --step %q — one of: %s", step, strings.Join(api.InitiativeReviewedSteps, ", ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.PutStepOutcome(cmd.Context(), args[0], step,
				api.StepOutcomeInput{Accepted: accepted, Changed: changed, Rejected: rejected})
			if err != nil {
				return handleArgumentAPIError(err)
			}
			outcome := written.Outcome
			summary := fmt.Sprintf("Recorded %s on #%d: %d accepted, %d changed and %d rejected, so it caught %d",
				outcome.Step, outcome.InitiativeNumber, outcome.Accepted, outcome.Changed, outcome.Rejected, outcome.Caught)
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), summary)
		},
	}
	cmd.Flags().StringVar(&step, "step", "", "The step whose review it was: "+strings.Join(api.InitiativeReviewedSteps, ", "))
	cmd.Flags().IntVar(&accepted, "accepted", 0, "The review's points taken as written")
	cmd.Flags().IntVar(&changed, "changed", 0, "The review's points taken after a change")
	cmd.Flags().IntVar(&rejected, "rejected", 0, "The review's points turned down")
	for _, name := range []string{"step", "accepted", "changed", "rejected"} {
		_ = cmd.MarkFlagRequired(name)
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the recorded outcome as JSON to stdout")
	return cmd
}

func newIssuesStepsCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "steps <issue>",
		Short: "Show an issue's planning depth, and what like issues cost at each depth",
		Long: "Prints the depth an issue was planned at, read from the documents it holds:\n" +
			"design where it holds a design, plan where it holds a plan, else one shot.\n" +
			"Beside it are the completed issues nearest it at each depth, with their\n" +
			"median cost. No catch is recorded for an issue, so the rule decides.",
		Example:     "  slate issues steps 412\n  slate issues steps 412 --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if selectsFields(cmd) {
				return printSelectedAnswer(cmd, func(ctx context.Context) error {
					_, err := client.GetIssueSteps(ctx, args[0])
					return err
				})
			}
			steps, err := client.GetIssueSteps(cmd.Context(), args[0])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), steps)
			}
			printIssueSteps(cmd.OutOrStdout(), steps)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the depth as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

func printIssueSteps(out io.Writer, steps api.IssueSteps) {
	_, _ = fmt.Fprintf(out, "#%d %s (%s)\n", steps.Number, steps.Title, steps.Status)
	documents := "none"
	if len(steps.Documents) > 0 {
		documents = strings.Join(steps.Documents, ", ")
	}
	_, _ = fmt.Fprintf(out, "  depth:      %s, from its documents: %s\n", strings.ReplaceAll(string(steps.Depth), "_", " "), documents)
	_, _ = fmt.Fprintf(out, "  recommends: %s\n", steps.Note)
	printRule(out, steps.Rule)
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  DEPTH\tLIKE IT\tMEDIAN COST")
	for _, depth := range steps.History {
		median := "—"
		if depth.CostP50 != nil {
			median = amount(*depth.CostP50)
		}
		_, _ = fmt.Fprintf(tw, "  %s\t%d\t%s\n", strings.ReplaceAll(string(depth.Depth), "_", " "), depth.Issues, median)
	}
	_ = tw.Flush()
}
