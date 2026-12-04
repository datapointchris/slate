package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// benefitFlags are --benefit-per-week and --benefit-reason, which the edit of
// an issue, an initiative and an idea each take. The judgment goes to its own
// route under slate.records.judge, after any other field the edit writes.
type benefitFlags struct {
	perWeek float64
	reason  string
}

// benefitHelpLong explains the two flags in the help of every edit that takes them.
const benefitHelpLong = "--benefit-per-week judges what having it done is worth per week, in the cost\n" +
	"unit of the weights in force (see: slate weights show), and --benefit-reason says\n" +
	"why. They go together, and replace an earlier judgment. `slate show` prints the\n" +
	"score the judgment gives it."

func (b *benefitFlags) register(cmd *cobra.Command) {
	f := cmd.Flags()
	f.Float64Var(&b.perWeek, "benefit-per-week", 0, "What having it done is worth per week, in the cost unit of the weights in force; needs --benefit-reason")
	f.StringVar(&b.reason, "benefit-reason", "", "Why it is worth that, for whoever weighs the score later; needs --benefit-per-week")
}

// judgment is the benefit the flags judge, or nil where neither is passed.
func (b *benefitFlags) judgment(cmd *cobra.Command) (*api.BenefitJudgment, error) {
	f := cmd.Flags()
	worth, why := f.Changed("benefit-per-week"), f.Changed("benefit-reason")
	switch {
	case !worth && !why:
		return nil, nil
	case worth != why:
		return nil, goclikit.UsageError(errors.New("--benefit-per-week and --benefit-reason go together — a judged benefit carries its reason"))
	case math.IsNaN(b.perWeek) || math.IsInf(b.perWeek, 0) || b.perWeek < 0:
		return nil, goclikit.UsageError(fmt.Errorf("--benefit-per-week %g: a benefit is 0 or more per week", b.perWeek))
	case strings.TrimSpace(b.reason) == "":
		return nil, goclikit.UsageError(errors.New("--benefit-reason cannot be empty — say why it is worth that"))
	}
	return &api.BenefitJudgment{BenefitPerWeek: b.perWeek, BenefitReason: b.reason}, nil
}

// editedJSONHelp is the --json help of every edit that takes the benefit flags.
const editedJSONHelp = `Output {"resource", "side_effects", "warnings"}, the record written as its resource, and any benefit judged under "benefit", as JSON to stdout`

// judgmentGrant is what an edit that only judges asks a service grant for. It
// reads the record for the answer it prints, then judges it.
var judgmentGrant = []string{scopeRecordsRead, scopeRecordsJudge}

func judgedLine(judged api.BenefitWritten) string {
	return fmt.Sprintf("Judged #%d worth %g %s per week: %s", judged.Number, judged.BenefitPerWeek, judged.BenefitUnit, judged.BenefitReason)
}

// runJudgment writes a judgment that an edit carried with no other field. read
// reads the record the edit names and answers its number. --json prints that
// read's resource as an edit's write answers it, read before the judgment, so
// its status shows the benefit and score from before it. The judgment's own
// answer is under `benefit`.
func runJudgment(cmd *cobra.Command, judgment api.BenefitJudgment, asJSON bool, read func(context.Context, *api.Client) (int, error)) error {
	client, err := newAPIClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	if !asJSON {
		number, err := read(cmd.Context(), client)
		if err != nil {
			return handleArgumentAPIError(err)
		}
		judged, err := client.JudgeBenefit(cmd.Context(), strconv.Itoa(number), judgment)
		if err != nil {
			return handleArgumentAPIError(err)
		}
		return reportWrite(cmd, false, nil, api.Effects(judged.SideEffects, judged.Warnings), judgedLine(judged))
	}
	resource, err := askForResource(cmd, func(ctx context.Context) error {
		_, err := read(ctx, client)
		return err
	})
	if err != nil {
		return handleArgumentAPIError(err)
	}
	body, err := json.Marshal(struct {
		Resource    json.RawMessage   `json:"resource"`
		SideEffects []api.WriteEffect `json:"side_effects"`
		Warnings    []api.WriteEffect `json:"warnings"`
	}{resource, noEffects.SideEffects, noEffects.Warnings})
	if err != nil {
		return err
	}
	written, err := readWritten(body)
	if err != nil {
		return err
	}
	judged, err := client.JudgeBenefit(cmd.Context(), strconv.Itoa(written.number()), judgment)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	return printEditedResource(cmd, body, written, &judged)
}

// noEffects is the effects of a record an edit only read, as the API writes an empty list.
var noEffects = api.WriteEffects{SideEffects: []api.WriteEffect{}, Warnings: []api.WriteEffect{}}

// judgeAfter writes the judgment an edit carried once the edit's fields are
// written, or nothing where it carried none. A refused judgment leaves the
// fields written, and the error says so.
func judgeAfter(cmd *cobra.Command, client *api.Client, number int, judgment *api.BenefitJudgment) (*api.BenefitWritten, error) {
	if judgment == nil {
		return nil, nil
	}
	judged, err := client.JudgeBenefit(cmd.Context(), strconv.Itoa(number), *judgment)
	if err != nil {
		return nil, fmt.Errorf("#%d's fields were written, and its benefit was not: %w", number, handleArgumentAPIError(err))
	}
	return &judged, nil
}

// reportEdit prints an edit's answer as reportWrite does. Where a judgment was
// written after it, the text adds the judgment's line and effects.
func reportEdit(cmd *cobra.Command, written any, effects api.WriteEffects, summary string, judged *api.BenefitWritten) error {
	if judged == nil {
		return reportWrite(cmd, false, written, effects, summary)
	}
	effects = api.WriteEffects{
		SideEffects: slices.Concat(effects.SideEffects, judged.SideEffects),
		Warnings:    slices.Concat(effects.Warnings, judged.Warnings),
	}
	return reportWrite(cmd, false, written, effects, summary+"\n"+judgedLine(*judged))
}

// printEditedWrite sends an edit asking for its resource answer, writes the
// judgment the edit carried, and prints both as printEditedResource does. The
// resource is the edit's answer, so its status shows the benefit from before
// the judgment.
func printEditedWrite(cmd *cobra.Command, client *api.Client, judgment *api.BenefitJudgment, send func(context.Context) error) error {
	body, err := askForResource(cmd, send)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	written, err := readWritten(body)
	if err != nil {
		return err
	}
	judged, judgeErr := judgeAfter(cmd, client, written.number(), judgment)
	if err := printEditedResource(cmd, body, written, judged); err != nil {
		return err
	}
	return judgeErr
}

// printEditedResource prints an edit's resource answer as printWrittenResource
// does. Where a judgment was written after it, the judgment's warnings go to
// stderr too, and its whole answer follows the API's keys under `benefit`.
func printEditedResource(cmd *cobra.Command, body json.RawMessage, written writtenResource, judged *api.BenefitWritten) error {
	if judged == nil {
		return printWritten(cmd, body, written)
	}
	benefit, err := json.Marshal(judged)
	if err != nil {
		return err
	}
	object := bytes.TrimSuffix(bytes.TrimSpace(body), []byte("}"))
	joined := slices.Concat(object, []byte(`,"benefit":`), benefit, []byte("}"))
	written.Warnings = slices.Concat(written.Warnings, judged.Warnings)
	return printWritten(cmd, joined, written)
}
