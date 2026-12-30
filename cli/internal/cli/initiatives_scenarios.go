package cli

import (
	"context"
	"fmt"
	"io"
	"strings"
	"text/tabwriter"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

func newInitiativesScenariosCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "scenarios <initiative>",
		Short: "Price each grouping of an initiative's open issues at the cost rates in force, the cheapest first",
		Long: "Prints a row for each grouping of the initiative's open issues: as filed, each\n" +
			"pair that a dependency joins merged into one issue, and each issue split in two.\n" +
			"\n" +
			"  GROUPING     what the row changes from the issues as filed\n" +
			"  ISSUES       how many issues the grouping files\n" +
			"  ROUNDS       how many of them land through a pull request with a review round\n" +
			"  COMPACTIONS  the sum of each issue's expected compactions in its largest session\n" +
			"  SESSIONS     one per issue\n" +
			"  each kind    the priced cost of that kind\n" +
			"  TOTAL        the kinds weighed into the unit of the weights in force\n" +
			"\n" +
			"A price adds a session's start, its compactions at the compaction rate, and a\n" +
			"review round where the issue lands with one. Each issue prices at worker.build's\n" +
			"rates. A row lacking a total has an issue with too little history or no rate.",
		Example:     "  slate initiatives scenarios 24\n  slate initiatives scenarios 24 --json | jq '.scenarios[0]'",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if selectsFields(cmd) {
				return printSelectedAnswer(cmd, func(ctx context.Context) error {
					_, err := client.GetInitiativeScenarios(ctx, args[0])
					return err
				})
			}
			scenarios, err := client.GetInitiativeScenarios(cmd.Context(), args[0])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), scenarios)
			}
			printInitiativeScenarios(cmd.OutOrStdout(), scenarios)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the scenarios as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

func optionalAmount(value *float64) string {
	if value == nil {
		return "-"
	}
	return amount(*value)
}

func printInitiativeScenarios(out io.Writer, scenarios api.InitiativeScenarios) {
	_, _ = fmt.Fprintf(out, "#%d %s: priced at %s's rates, in %s\n", scenarios.Number, scenarios.Title, scenarios.RunKind, scenarios.Unit)
	if scenarios.Unpriced != nil {
		_, _ = fmt.Fprintln(out, *scenarios.Unpriced)
	}
	kinds := spentKinds(scenarioKinds(scenarios))
	heading := make([]string, 0, len(kinds))
	for _, kind := range kinds {
		heading = append(heading, strings.ToUpper(tokenKindWord(kind)))
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintf(tw, "  GROUPING\tISSUES\tROUNDS\tCOMPACTIONS\tSESSIONS\t%s\tTOTAL\n", strings.Join(heading, "\t"))
	for _, row := range scenarios.Scenarios {
		cells := make([]string, 0, len(kinds))
		for _, kind := range kinds {
			if row.Amounts == nil {
				cells = append(cells, "-")
				continue
			}
			cells = append(cells, amount((*row.Amounts)[kind]))
		}
		_, _ = fmt.Fprintf(tw, "  %s\t%d\t%d\t%s\t%d\t%s\t%s\n", row.Grouping, row.Issues, row.ReviewRounds,
			optionalAmount(row.ExpectedCompactions), row.NewSessions, strings.Join(cells, "\t"), optionalAmount(row.Total))
	}
	_ = tw.Flush()
}

// scenarioKinds is every kind some row's priced cost holds, each once.
func scenarioKinds(scenarios api.InitiativeScenarios) api.Amounts {
	kinds := api.Amounts{}
	for _, row := range scenarios.Scenarios {
		if row.Amounts == nil {
			continue
		}
		for kind := range *row.Amounts {
			kinds[kind] = 0
		}
	}
	return kinds
}
