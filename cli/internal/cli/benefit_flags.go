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

// judgmentGrant is what an edit that only judges asks a service grant for. It
// reads the record to learn its number, then judges it.
var judgmentGrant = []string{scopeRecordsRead, scopeRecordsJudge}

func judgedLine(judged api.BenefitWritten) string {
	return fmt.Sprintf("Judged #%d worth %g %s per week: %s", judged.Number, judged.BenefitPerWeek, judged.BenefitUnit, judged.BenefitReason)
}

// runJudgment writes a judgment that an edit carried with no other field. read
// reads the record the edit names and answers its number, so a name or an id
// resolves and a record of another kind is refused. --json prints the
// judgment's resource answer, read after it.
func runJudgment(cmd *cobra.Command, judgment api.BenefitJudgment, asJSON bool, read func(context.Context, *api.Client) (int, error)) error {
	client, err := newAPIClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	number, err := read(cmd.Context(), client)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	if asJSON {
		return printWrittenResource(cmd, func(ctx context.Context) error {
			_, err := client.JudgeBenefit(ctx, strconv.Itoa(number), judgment)
			return err
		})
	}
	judged, err := client.JudgeBenefit(cmd.Context(), strconv.Itoa(number), judgment)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	return reportWrite(cmd, false, nil, api.Effects(judged.SideEffects, judged.Warnings), judgedLine(judged))
}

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

// printEditedWrite sends an edit asking for its resource answer, then the
// judgment the edit carried, and prints the last answer as
// printWrittenResource does. The judgment's answer is read after both writes,
// so it carries the edit's effects before its own. A refused judgment prints
// the edit's answer, and the error says the fields were written.
func printEditedWrite(cmd *cobra.Command, client *api.Client, judgment *api.BenefitJudgment, send func(context.Context) error) error {
	edited, err := askForResource(cmd, send)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	written, err := readWritten(edited)
	if err != nil {
		return err
	}
	if judgment == nil {
		return printWritten(cmd, edited, written)
	}
	judged, err := askForResource(cmd, func(ctx context.Context) error {
		_, err := client.JudgeBenefit(ctx, strconv.Itoa(written.number()), *judgment)
		return err
	})
	if err != nil {
		if printErr := printWritten(cmd, edited, written); printErr != nil {
			return printErr
		}
		return fmt.Errorf("#%d's fields were written, and its benefit was not: %w", written.number(), handleArgumentAPIError(err))
	}
	both, err := effectsJoined(edited, judged)
	if err != nil {
		return err
	}
	if written, err = readWritten(both); err != nil {
		return err
	}
	return printWritten(cmd, both, written)
}

// writtenEnvelope is a write's resource answer, its keys in the API's order.
type writtenEnvelope struct {
	SideEffects []json.RawMessage `json:"side_effects"`
	Warnings    []json.RawMessage `json:"warnings"`
	Resource    json.RawMessage   `json:"resource"`
}

// effectsJoined is the later write's resource answer, with the earlier
// write's side effects and warnings before its own.
func effectsJoined(earlier, later json.RawMessage) (json.RawMessage, error) {
	var first, last writtenEnvelope
	if err := json.Unmarshal(earlier, &first); err != nil {
		return nil, fmt.Errorf("decode the API's write answer: %w", err)
	}
	if err := json.Unmarshal(later, &last); err != nil {
		return nil, fmt.Errorf("decode the API's write answer: %w", err)
	}
	joined := writtenEnvelope{
		SideEffects: append(slices.Clip(first.SideEffects), last.SideEffects...),
		Warnings:    append(slices.Clip(first.Warnings), last.Warnings...),
		Resource:    last.Resource,
	}
	var out bytes.Buffer
	encoder := json.NewEncoder(&out)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(joined); err != nil {
		return nil, err
	}
	return bytes.TrimSpace(out.Bytes()), nil
}
