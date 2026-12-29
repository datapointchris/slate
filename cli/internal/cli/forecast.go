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
			if selectsFields(cmd) {
				return printSelectedAnswer(cmd, func(ctx context.Context) error {
					_, err := client.GetForecast(ctx, api.ForecastFilter{Lane: lane, By: by}, issueZone())
					return err
				})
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
	addFieldsFlag(cmd)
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
			dayOrWhy(slot.P50Date, (*string)(slot.Undated)), dayOrWhy(slot.P85Date, (*string)(slot.Undated)), amount(slot.CostLeft), amount(slot.CostAhead), slot.Title)
	}
	_ = tw.Flush()
	if hidden := len(lane.Slots) - forecastSlotsShown; hidden > 0 {
		last := lane.Slots[len(lane.Slots)-1]
		_, _ = fmt.Fprintf(out, "  %d more; the last finishes by %s at p50 and %s at p85\n",
			hidden, dayOrWhy(last.P50Date, (*string)(last.Undated)), dayOrWhy(last.P85Date, (*string)(last.Undated)))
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
			p50, p85 = dayOrWhy(group.P50Date, (*string)(group.Undated)), dayOrWhy(group.P85Date, (*string)(group.Undated))
		}
		_, _ = fmt.Fprintf(tw, "  %s\t%s\t%d\t%s\t%s\t%s\t%s\t%s\n", name, status, len(group.Slots), p50, p85, closed, days, title)
	}
	_ = tw.Flush()
}

// undatedReasons says why a date is missing, keyed by each reason forecast.schema.json lists.
var undatedReasons = map[string]undatedReason{
	"too_little_history": {label: "too little history", sentence: "its lane has too few whole weeks of closes to draw from"},
	"no_finish":          {label: "no finish", sentence: "its lane's arrivals outrun its closes, so the work ahead never runs out"},
	"unpriced_ahead":     {label: "unpriced ahead", sentence: "a slot at or ahead of it has no cost to price"},
	undatedBeyondHorizon: {label: "beyond", sentence: "the runs that finish it take longer than the horizon"},
}

// undatedBeyondHorizon is the reason a slot whose runs outlast the horizon carries.
const undatedBeyondHorizon = "beyond_horizon"

// undatedReason is one reason for a missing date: short in a cell, and whole where a slot is read.
type undatedReason struct {
	label, sentence string
}

// dayOrWhy writes a forecast day, or why it has none.
func dayOrWhy(day, undated *string) string {
	if day != nil {
		return *day
	}
	if undated != nil {
		if reason, ok := undatedReasons[*undated]; ok {
			return reason.label
		}
		return *undated
	}
	return "—"
}
