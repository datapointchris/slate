package cli

import (
	"fmt"
	"io"
	"math"
	"strconv"
	"text/tabwriter"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// recordScoring is a record's score and estimates, which every show of an
// issue, initiative or idea carries beside the record.
type recordScoring struct {
	Score    *api.RecordScore     `json:"score,omitempty"`
	Estimate *api.RecordEstimates `json:"estimate,omitempty"`
}

// readScoring reads the score and estimates of a record that a kind's own show
// read by its own route. A failed read is named on stderr, and the show goes on
// without them.
func readScoring(cmd *cobra.Command, client *api.Client, number int) recordScoring {
	record, err := client.GetRecord(cmd.Context(), strconv.Itoa(number), issueZone(), nil)
	if err != nil {
		_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "Warning: the record's score was not read: %v\n", handleAPIError(err))
		return recordScoring{}
	}
	return recordScoring{Score: record.Score, Estimate: record.Estimate}
}

// bandNames reads each payback band as a show prints it.
var bandNames = map[string]string{
	"week":       "pays back within a week",
	"month":      "pays back within a month",
	"quarter":    "pays back within a quarter",
	"longer":     "pays back in over a quarter",
	"no_benefit": "no benefit",
	"unscored":   "unscored",
}

func bandName(band string) string {
	if name, ok := bandNames[band]; ok {
		return name
	}
	return band
}

// amount writes a cost or an estimate short: as a token count does past a
// thousand, and to four figures under it, so 0.5 hours reads 0.5.
func amount(value float64) string {
	if math.Abs(value) >= 1e3 {
		return shortTokenCount(value)
	}
	return strconv.FormatFloat(value, 'g', 4, 64)
}

func printScoring(out io.Writer, scoring recordScoring) {
	if scoring.Score != nil {
		printScore(out, *scoring.Score)
	}
	if scoring.Estimate != nil {
		printEstimates(out, *scoring.Estimate)
	}
}

// printScore prints the score and each factor with its weight, as Slurm's
// sprio prints a job's priority.
func printScore(out io.Writer, score api.RecordScore) {
	field := func(label, value string) {
		_, _ = fmt.Fprintf(out, "  %-12s %s\n", label+":", value)
	}
	if score.Score == nil {
		_, _ = fmt.Fprintf(out, "\nScore: %s\n", bandName(string(score.Band)))
	} else {
		_, _ = fmt.Fprintf(out, "\nScore: %.2f, %s\n", *score.Score, bandName(string(score.Band)))
	}
	if score.BenefitPerWeek != nil {
		unit := score.Unit
		if score.BenefitUnit != nil {
			unit = *score.BenefitUnit
		}
		field("benefit", fmt.Sprintf("%s %s per week: %s", amount(*score.BenefitPerWeek), unit, strValue(score.BenefitReason)))
	}
	if score.Cost != nil {
		field("cost", fmt.Sprintf("%s %s, %s spent", amount(*score.Cost), score.Unit, amount(score.Spent)))
	}
	field("note", score.Note)
	if score.EffectiveScore != nil && (score.Score == nil || *score.EffectiveScore != *score.Score) {
		effective := fmt.Sprintf("%.2f", *score.EffectiveScore)
		if score.InheritedFrom != nil {
			effective += fmt.Sprintf(", from #%d", *score.InheritedFrom)
		}
		field("effective", effective)
	}
	if score.PlacedScore != nil && score.PlacedTS != nil {
		field("placed", fmt.Sprintf("%.2f at %s", *score.PlacedScore, score.PlacedTS.Local().Format("2006-01-02 15:04 MST")))
	}
	if len(score.Factors) == 0 {
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  FACTOR\tVALUE\tWEIGHT\tWEIGHTED")
	for _, factor := range score.Factors {
		_, _ = fmt.Fprintf(tw, "  %s\t%.2f\t%g\t%.2f\n", factor.Name, factor.Value, factor.Weight, factor.Weighted)
	}
	_ = tw.Flush()
}

// printEstimates prints the first estimate, which stays, and the latest where a
// later one was added beside it.
func printEstimates(out io.Writer, estimates api.RecordEstimates) {
	printEstimate(out, "Estimate", estimates.First)
	if estimates.Count > 1 {
		printEstimate(out, fmt.Sprintf("Latest of %d estimates", estimates.Count), estimates.Latest)
	}
}

func printEstimate(out io.Writer, heading string, estimate api.Estimate) {
	when := estimate.EstimatedTS.Local().Format("2006-01-02")
	if estimate.TooLittleHistory {
		_, _ = fmt.Fprintf(out, "\n%s (%s, %s): too little history: %d %s like it\n",
			heading, estimate.RecordKind, when, estimate.RecordsLikeIt, plural(estimate.RecordsLikeIt, "record", "records"))
		return
	}
	_, _ = fmt.Fprintf(out, "\n%s (%s, %s): from %d records like it, in %s\n", heading, estimate.RecordKind, when, estimate.RecordsLikeIt, estimate.Unit)
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  KIND\tP10\tP50\tP90\tRECORDS WITH IT")
	if estimate.CostP10 != nil && estimate.CostP50 != nil && estimate.CostP90 != nil {
		_, _ = fmt.Fprintf(tw, "  cost\t%s\t%s\t%s\t%d\n", amount(*estimate.CostP10), amount(*estimate.CostP50), amount(*estimate.CostP90), estimate.RecordsLikeIt)
	}
	for _, kind := range estimate.Kinds {
		_, _ = fmt.Fprintf(tw, "  %s\t%s\t%s\t%s\t%d\n", kind.Kind, amount(kind.P10), amount(kind.P50), amount(kind.P90), kind.RecordsWithIt)
	}
	_ = tw.Flush()
}
