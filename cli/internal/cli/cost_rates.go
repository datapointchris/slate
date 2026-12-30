package cli

import (
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"slices"
	"text/tabwriter"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// A cost-rates command meets a 404 where the API predates the cost rates routes.
var costRatesHints = []string{
	"See which API slate is pointed at: slate auth status",
}

func newCostRatesCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "cost-rates",
		Short: "Push the rates each price reads, and read the rates in force",
		Long: "A cost rate is what one event costs a session, by kind, as the warehouse measured\n" +
			"it over a window: a session's start to its first edit, an automatic compaction to\n" +
			"the session's next edit, or one review round. Each rate is held per run kind, such\n" +
			"as worker.build, the empty run kind for a person's session, or null across every\n" +
			"run kind.\n" +
			"\n" +
			"An issue's FitsOneSession condition and `slate initiatives scenarios` price from\n" +
			"them. With none pushed, the condition reads Unknown with reason NoCostRates.",
		Example: "  slate cost-rates show\n" +
			"  slate cost-rates set --file rates.json",
	})
	goclikit.WithRecoveryHints(cmd, costRatesHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading, newCostRatesShowCommand())...)
	cmd.AddCommand(inGroup(groupChanging, newCostRatesSetCommand())...)
	return cmd
}

func newCostRatesShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "show",
		Short:       "Show each rate in force: its event, run kind, window, count, and each kind's p50 and p90",
		Example:     "  slate cost-rates show\n  slate cost-rates show --json | jq '.rates[] | select(.event == \"compaction\")'",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			rates, err := client.GetCostRates(cmd.Context())
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), rates)
			}
			printCostRates(cmd.OutOrStdout(), rates)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the rates in force as JSON to stdout")
	return cmd
}

func newCostRatesSetCommand() *cobra.Command {
	var (
		file   string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "set --file <path|->",
		Short: "Set each rate a push names, keeping every rate it leaves out",
		Long: "Sends the JSON object --file holds, or stdin, as the push:\n" +
			"{\"rates\": [{\"event\", \"run_kind\", \"window_start_ts\", \"window_end_ts\", \"count\", \"p50\", \"p90\"}]}.\n" +
			"event is session_start, compaction or review_round. run_kind is null or absent for\n" +
			"every run kind. p50 and p90 name the same kinds, such as cache_read.\n" +
			"\n" +
			"A rate counting under half the events behind the one held keeps the held rate and\n" +
			"warns cost_rate_kept. A push changing no rate warns cost_rates_unchanged.",
		Example: "  slate cost-rates set --file rates.json\n" +
			"  slate cost-rates set --file - --json < rates.json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeCostRatesWrite),
		RunE: func(cmd *cobra.Command, _ []string) error {
			body, err := readBodyFlag(cmd, "file", file)
			if err != nil {
				return err
			}
			if !json.Valid([]byte(body)) {
				return goclikit.UsageError(fmt.Errorf("the push holds no JSON object of rates"))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.SetCostRates(cmd.Context(), json.RawMessage(body), issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			summary := fmt.Sprintf("%d %s in force.", len(written.CostRates.Rates), plural(len(written.CostRates.Rates), "cost rate", "cost rates"))
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), summary)
		},
	}
	cmd.Flags().StringVar(&file, "file", "", "The file holding the push, or - for stdin (default stdin)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func runKindLabel(runKind *string) string {
	switch {
	case runKind == nil:
		return "every run kind"
	case *runKind == "":
		return "a person's session"
	}
	return *runKind
}

func printCostRates(out io.Writer, rates api.CostRates) {
	if len(rates.Rates) == 0 {
		_, _ = fmt.Fprintln(out, "No cost rates pushed, so every FitsOneSession reads Unknown. slate cost-rates set pushes them.")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "EVENT\tRUN KIND\tWINDOW\tCOUNT\tKIND\tP50\tP90")
	for _, rate := range rates.Rates {
		window := rate.WindowStartTS.Local().Format("2006-01-02") + " to " + rate.WindowEndTS.Local().Format("2006-01-02")
		for i, kind := range slices.Sorted(maps.Keys(rate.P50)) {
			event, runKind, span, count := "", "", "", ""
			if i == 0 {
				event, runKind, span, count = string(rate.Event), runKindLabel(rate.RunKind), window, groupedDigits(rate.Count)
			}
			_, _ = fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", event, runKind, span, count, tokenKindWord(kind),
				amount(rate.P50[kind]), amount(rate.P90[kind]))
		}
	}
	_ = tw.Flush()
}
