package cli

import (
	"fmt"
	"io"
	"slices"
	"strings"
	"text/tabwriter"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// forecastSlotsShown is how many slots of a lane the text prints; --json carries every one.
const forecastSlotsShown = 25

func newForecastCommand() *cobra.Command {
	var (
		asJSON   bool
		lane, by string
	)
	cmd := &cobra.Command{
		Use:   "forecast",
		Short: "Forecast when each lane's open work finishes, from the cost each lane closed a week",
		Long: "Prints the p50 and p85 date by which each slot in the order finishes. The\n" +
			"initiative lane is each active initiative. The free lane is each open root\n" +
			"issue in no initiative.\n" +
			"\n" +
			"A Monte Carlo draws whole past weeks at random, and burns each week's cost\n" +
			"closed less the cost new to the lane off what every slot ahead has left.\n" +
			"A lane whose arrivals outrun its closes gets no dates, and neither does one\n" +
			"with too few weeks of closes. A slot with no cost to price leaves it and each\n" +
			"slot behind it undated. A missing date names why in its cell.\n" +
			"\n" +
			"--by groups the same slots, finishing when the last does. --by initiative\n" +
			"adds each initiative's cost closed each week, and a completed one's days from\n" +
			"its first worklog started by its completion.",
		Example: "  slate forecast\n" +
			"  slate forecast --lane free\n" +
			"  slate forecast --by initiative --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if lane != "" && !slices.Contains(api.ForecastLanes, lane) {
				return goclikit.UsageError(fmt.Errorf("unknown --lane %q — one of: %s", lane, strings.Join(api.ForecastLanes, ", ")))
			}
			if by != "" && !slices.Contains(api.ForecastGroupings, by) {
				return goclikit.UsageError(fmt.Errorf("unknown --by %q — one of: %s", by, strings.Join(api.ForecastGroupings, ", ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			forecast, err := client.GetForecast(cmd.Context(), api.ForecastFilter{Lane: lane, By: by}, issueZone())
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), forecast)
			}
			printForecast(cmd.OutOrStdout(), forecast)
			return nil
		},
	}
	cmd.Flags().StringVar(&lane, "lane", "", "One lane: initiative or free; both where none is named")
	cmd.Flags().StringVar(&by, "by", "", "Group the slots by initiative or by pursuit")
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the forecast as JSON to stdout")
	return cmd
}

func printForecast(out io.Writer, forecast api.Forecast) {
	_, _ = fmt.Fprintf(out, "Costs in %s, from up to %d whole weeks of closes and %d runs\n",
		forecast.Unit, forecast.WeeksOfHistory, forecast.Runs)
	for _, lane := range forecast.Lanes {
		_, _ = fmt.Fprintln(out)
		printLaneForecast(out, lane)
	}
	if forecast.By != nil {
		_, _ = fmt.Fprintf(out, "\nBy %s (%d):\n", *forecast.By, len(forecast.Groups))
		printForecastGroups(out, forecast.Groups)
	}
}

func printLaneForecast(out io.Writer, lane api.LaneForecast) {
	heading := fmt.Sprintf("%s lane: %d weeks of closes", lane.Lane, lane.WeeksOfCloses)
	if lane.ClosedPerWeek != nil && lane.ArrivingPerWeek != nil {
		heading += fmt.Sprintf(", %s closed a week, %s arriving", amount(*lane.ClosedPerWeek), amount(*lane.ArrivingPerWeek))
	}
	_, _ = fmt.Fprintln(out, heading)
	if lane.Note != nil {
		_, _ = fmt.Fprintf(out, "  %s\n", *lane.Note)
	}
	if lane.NoFinish || lane.TooLittleHistory {
		left := 0.0
		for _, slot := range lane.Slots {
			left += slot.CostLeft
		}
		_, _ = fmt.Fprintf(out, "  %d %s, %s left\n", len(lane.Slots), plural(len(lane.Slots), "slot", "slots"), amount(left))
		return
	}
	if len(lane.Slots) == 0 {
		_, _ = fmt.Fprintln(out, "  no open slot")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  #\tSLOT\tP50\tP85\tLEFT\tAHEAD\tTITLE")
	for _, slot := range lane.Slots[:min(len(lane.Slots), forecastSlotsShown)] {
		_, _ = fmt.Fprintf(tw, "  %d\t#%d\t%s\t%s\t%s\t%s\t%s\n", slot.Position, slot.Number,
			dayOrWhy(slot.P50Date, slot.Undated), dayOrWhy(slot.P85Date, slot.Undated), amount(slot.CostLeft), amount(slot.CostAhead), slot.Title)
	}
	_ = tw.Flush()
	if hidden := len(lane.Slots) - forecastSlotsShown; hidden > 0 {
		last := lane.Slots[len(lane.Slots)-1]
		_, _ = fmt.Fprintf(out, "  %d more; the last finishes by %s at p50 and %s at p85\n",
			hidden, dayOrWhy(last.P50Date, last.Undated), dayOrWhy(last.P85Date, last.Undated))
	}
}

func printForecastGroups(out io.Writer, groups []api.ForecastGroup) {
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  GROUP\tSTATUS\tSLOTS\tP50\tP85\tCLOSED/WEEK\tDAYS\tTITLE")
	for _, group := range groups {
		name, status, title := "none", "", ""
		if group.Number != nil {
			name = fmt.Sprintf("#%d", *group.Number)
		}
		if group.Status != nil {
			status = *group.Status
		}
		if group.Title != nil {
			title = *group.Title
		}
		closed, days := "", ""
		if group.ClosedPerWeek != nil {
			closed = amount(*group.ClosedPerWeek)
		}
		if group.DaysToComplete != nil {
			days = fmt.Sprintf("%.1f", *group.DaysToComplete)
		}
		p50, p85 := "", ""
		if len(group.Slots) > 0 {
			p50, p85 = dayOrWhy(group.P50Date, group.Undated), dayOrWhy(group.P85Date, group.Undated)
		}
		_, _ = fmt.Fprintf(tw, "  %s\t%s\t%d\t%s\t%s\t%s\t%s\t%s\n", name, status, len(group.Slots), p50, p85, closed, days, title)
	}
	_ = tw.Flush()
}

// undatedLabels says in a cell why a date is missing, keyed by the API's
// undated reason.
var undatedLabels = map[string]string{
	"too_little_history": "too little history",
	"no_finish":          "no finish",
	"unpriced_ahead":     "unpriced ahead",
	"beyond_horizon":     "beyond",
}

// dayOrWhy writes a forecast day, or why it has none.
func dayOrWhy(day, undated *string) string {
	if day != nil {
		return *day
	}
	if undated != nil {
		if label, ok := undatedLabels[*undated]; ok {
			return label
		}
		return *undated
	}
	return "—"
}
