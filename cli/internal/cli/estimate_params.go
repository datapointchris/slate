package cli

import (
	"bytes"
	"fmt"
	"io"
	"strconv"
	"text/tabwriter"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// An estimate-params command meets a 404 where the API predates the estimate-params routes.
var estimateParamsHints = []string{
	"See which API slate is pointed at: slate auth status",
}

func newEstimateParamsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "estimate-params",
		Short: "Fit the constants each estimate draws its nearest completed records with, and read each set fitted",
		Long: "An estimate is the p10, p50 and p90 of the nearest completed records of its kind.\n" +
			"Seven constants draw them: nearest, how many stand behind one estimate, and what\n" +
			"another type, repo, landing or initiative membership adds to the distance between\n" +
			"two records, with the weight of the log2 ratio of their description lengths and\n" +
			"of their paths.\n" +
			"\n" +
			"A fit scores candidate sets by a walk-forward backtest: each issue completed in the\n" +
			"last 90 days is estimated only from the issues that closed before it, and its p50\n" +
			"is compared with what it spent. The error is the median of |ln(p50 / spent)|, so\n" +
			"0.69 is a p50 off by a factor of two at the median. Coverage is the share whose\n" +
			"cost fell between p10 and p90. The newest set is in force, and each estimate names\n" +
			"the set it drew with. With none fitted, the code's constants hold. An upkeep finish\n" +
			"fits once the newest set is a week old.",
		Example: "  slate estimate-params show\n" +
			"  slate estimate-params fit\n" +
			"  slate estimate-params list",
	})
	goclikit.WithRecoveryHints(cmd, estimateParamsHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading, newEstimateParamsShowCommand(), newEstimateParamsListCommand())...)
	cmd.AddCommand(inGroup(groupChanging, newEstimateParamsFitCommand())...)
	return cmd
}

func newEstimateParamsShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "show",
		Short:       "Show the set in force: each constant, and the score its fit found",
		Example:     "  slate estimate-params show\n  slate estimate-params show --json | jq .nearest",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			params, err := client.GetEstimateParams(cmd.Context())
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), params)
			}
			printEstimateParams(cmd.OutOrStdout(), params, nil)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the set in force as JSON to stdout")
	return cmd
}

func newEstimateParamsListCommand() *cobra.Command {
	var (
		asJSON bool
		limit  int
	)
	cmd := &cobra.Command{
		Use:         "list",
		Short:       "List every fitted set, the newest first, with its score beside the score of the set it replaced",
		Long:        "The first row is the one in force. The code's constants are no row, so they are never listed.",
		Example:     "  slate estimate-params list\n  slate estimate-params list --limit 3 --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			rows, err := client.ListEstimateParams(cmd.Context(), limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), rows)
			}
			printEstimateParamsList(cmd.OutOrStdout(), rows)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output every fitted set as JSON to stdout")
	addLimitFlag(cmd, &limit)
	return cmd
}

func newEstimateParamsFitCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "fit",
		Short: "Fit the constants over the issues completed in the last 90 days, and put the best set in force",
		Long: "The search starts from the set in force and moves one constant at a time while the\n" +
			"move lowers the error, so the new set scores no worse over those issues. It prints\n" +
			"each constant and the score of the new set beside the set it replaced, over the same\n" +
			"issues. The search stops 20 seconds after the request began and keeps its best set,\n" +
			"warning estimate_fit_cut_short. Where no issue can be scored it writes nothing and\n" +
			"warns estimate_params_unscored. An upkeep finish runs the same fit once a week.",
		Example:     "  slate estimate-params fit\n  slate estimate-params fit --json | jq '{error: .estimate_params.error, before: .estimate_params.previous_error}'",
		Args:        cobra.NoArgs,
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			fitted, err := client.FitEstimateParams(cmd.Context(), issueZone())
			if err != nil {
				return handleAPIError(err)
			}
			var table bytes.Buffer
			printEstimateParams(&table, fitted.EstimateParams, &fitted.Previous)
			return reportWrite(cmd, asJSON, fitted, api.Effects(fitted.SideEffects, fitted.Warnings), string(bytes.TrimRight(table.Bytes(), "\n")))
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the set in force and the set it replaced, with the write's side effects and warnings, as JSON to stdout")
	return cmd
}

func estimateParamsName(params api.EstimateParams) string {
	if params.ID == nil {
		return "code's constants"
	}
	return "set " + strconv.Itoa(*params.ID)
}

func ratio(value float64) string { return strconv.FormatFloat(value, 'g', 4, 64) }

func scoreOrDash(value *float64, format func(float64) string) string {
	if value == nil {
		return "-"
	}
	return format(*value)
}

func share(value float64) string { return strconv.FormatFloat(value*100, 'f', 0, 64) + "%" }

func error3(value float64) string { return strconv.FormatFloat(value, 'f', 3, 64) }

// printEstimateParams prints each constant of params, and beside it those of previous where a fit replaced it.
func printEstimateParams(out io.Writer, params api.EstimateParams, previous *api.EstimateParams) {
	if params.Fitted && params.FittedTS != nil && params.Targets != nil && params.WindowStartTS != nil && params.WindowEndTS != nil {
		_, _ = fmt.Fprintf(out, "%s in force, fitted %s by %s over %s issues closed %s to %s.\n", estimateParamsName(params),
			params.FittedTS.Local().Format("2006-01-02 15:04 MST"), strValue(params.FittedBy), groupedDigits(*params.Targets),
			params.WindowStartTS.Local().Format("2006-01-02"), params.WindowEndTS.Local().Format("2006-01-02"))
	} else {
		_, _ = fmt.Fprintln(out, "The code's constants are in force: no set was fitted.")
	}
	columns := []api.EstimateParams{params}
	if previous != nil && estimateParamsName(*previous) != estimateParamsName(params) {
		columns = append(columns, *previous)
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	header := "CONSTANT"
	for _, column := range columns {
		header += "\t" + estimateParamsName(column)
	}
	_, _ = fmt.Fprintln(tw, header)
	rows := []struct {
		name  string
		value func(api.EstimateParams) string
	}{
		{"nearest", func(p api.EstimateParams) string { return strconv.Itoa(p.Nearest) }},
		{"other_type", func(p api.EstimateParams) string { return ratio(p.OtherType) }},
		{"other_repo", func(p api.EstimateParams) string { return ratio(p.OtherRepo) }},
		{"other_landing", func(p api.EstimateParams) string { return ratio(p.OtherLanding) }},
		{"other_membership", func(p api.EstimateParams) string { return ratio(p.OtherMembership) }},
		{"length_ratio", func(p api.EstimateParams) string { return ratio(p.LengthRatio) }},
		{"paths_ratio", func(p api.EstimateParams) string { return ratio(p.PathsRatio) }},
	}
	for _, row := range rows {
		line := row.name
		for _, column := range columns {
			line += "\t" + row.value(column)
		}
		_, _ = fmt.Fprintln(tw, line)
	}
	if params.Fitted {
		// The previous set's score over these issues is the new set's previous_error, whatever that set scored when fitted.
		errors, coverages := "error\t"+scoreOrDash(params.Error, error3), "coverage\t"+scoreOrDash(params.Coverage, share)
		if len(columns) > 1 {
			errors += "\t" + scoreOrDash(params.PreviousError, error3)
			coverages += "\t" + scoreOrDash(params.PreviousCoverage, share)
		}
		_, _ = fmt.Fprintln(tw, errors)
		_, _ = fmt.Fprintln(tw, coverages)
	}
	_ = tw.Flush()
	if params.Fitted && params.SetsScored != nil && params.SearchSeconds != nil && params.SearchConverged != nil {
		ended := "converged: a round moved no constant"
		if !*params.SearchConverged {
			ended = "stopped before a round moved no constant"
		}
		_, _ = fmt.Fprintf(out, "The search scored %d sets in %.2f s and %s.\n", *params.SetsScored, *params.SearchSeconds, ended)
	}
}

func printEstimateParamsList(out io.Writer, rows []api.EstimateParams) {
	if len(rows) == 0 {
		_, _ = fmt.Fprintln(out, "No set fitted; the code's constants are in force. slate estimate-params fit fits one.")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "ID\tFITTED\tBY\tISSUES\tERROR\tBEFORE\tCOVERAGE\tBEFORE\tNEAREST\tTYPE\tREPO\tLANDING\tMEMBERSHIP\tLENGTH\tPATHS")
	for _, row := range rows {
		fitted, targets := "-", "-"
		if row.FittedTS != nil {
			fitted = row.FittedTS.Local().Format("2006-01-02 15:04 MST")
		}
		if row.Targets != nil {
			targets = groupedDigits(*row.Targets)
		}
		_, _ = fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%d\t%s\t%s\t%s\t%s\t%s\t%s\n", strconv.Itoa(intValue(row.ID)), fitted,
			strValue(row.FittedBy), targets, scoreOrDash(row.Error, error3), scoreOrDash(row.PreviousError, error3),
			scoreOrDash(row.Coverage, share), scoreOrDash(row.PreviousCoverage, share), row.Nearest, ratio(row.OtherType),
			ratio(row.OtherRepo), ratio(row.OtherLanding), ratio(row.OtherMembership), ratio(row.LengthRatio), ratio(row.PathsRatio))
	}
	_ = tw.Flush()
}

func intValue(value *int) int {
	if value == nil {
		return 0
	}
	return *value
}
