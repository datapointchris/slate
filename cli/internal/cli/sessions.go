package cli

import (
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

var usageNotReplaced = []string{"usage_unchanged", "usage_stale"}

var sessionHints = []string{
	"A session slate has not seen appears once something reports it: slate sessions report <session> --file <amounts.json>",
	"Show what a session spent: slate sessions show <session>",
}

func newSessionsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "sessions",
		Short: "Report and read what each agent session spent, by kind, split across the worklogs it joined",
		Long: "A session's spending is amounts by kind, such as a Claude Code session's four\n" +
			"token kinds: uncached input, cache write, cache read and output. `report` sends\n" +
			"every moment a session has spent at, each with its amounts, as one report. slate\n" +
			"puts each moment in the worklog span the session was in when it was spent, and\n" +
			"keeps the rest as the session's alone. A report replaces the one before, so a\n" +
			"reporter sends the whole session each time and counts nothing twice. The weights\n" +
			"in force weigh each kind into one cost, and a kind they leave out counts 0 and\n" +
			"warns.\n" +
			"\n" +
			"`show` prints a session's amounts in all, in each worklog, and outside them.\n" +
			"`slate worklogs show` prints a worklog's.",
		Example: "  slate sessions show \"$" + claudeCodeSessionEnv + "\"           this session's tokens, by worklog\n" +
			"  slate sessions report <session> --file amounts.json  replace what it spent",
	})
	goclikit.WithRecoveryHints(cmd, sessionHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading, goclikit.WithRecoveryHints(newSessionsShowCommand(), sessionHints...))...)
	cmd.AddCommand(inGroup(groupChanging, newSessionsReportCommand())...)
	return cmd
}

func newSessionsReportCommand() *cobra.Command {
	var (
		asJSON bool
		file   string
	)
	cmd := &cobra.Command{
		Use:   "report <session> [--file <amounts.json>]",
		Short: "Replace what a session spent with a report of every moment it spent at, by kind",
		Long: "Sends the JSON object --file holds, or stdin, as the session's whole report:\n" +
			"{\"host\": ..., \"moments\": [{\"key\", \"spent_ts\", \"model\", \"subagent\", \"amounts\"}]}.\n" +
			"A moment's key is the reporter's own and unique across sessions, such as a model\n" +
			"message's id, and its amounts name each kind it spent, such as uncached_input.\n" +
			"\n" +
			"Each moment the report names is kept, and each one slate held that it leaves out\n" +
			"is deleted. A report that read less of the session than slate holds changes\n" +
			"nothing and warns usage_stale. Reporting the same moments again changes nothing\n" +
			"and warns usage_unchanged.",
		Example: "  slate sessions report 6b3f0c1e-2d4a-4e8b-9c7d-0a1b2c3d4e51 --file amounts.json\n" +
			"  producer | slate sessions report 6b3f0c1e-2d4a-4e8b-9c7d-0a1b2c3d4e51 --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeSessionsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			session := args[0]
			body, err := readBodyFlag(cmd, "file", file)
			if err != nil {
				return err
			}
			var report api.SessionAmountsReport
			if err := json.Unmarshal([]byte(body), &report); err != nil {
				return goclikit.UsageError(fmt.Errorf("the report holds no JSON object of host and moments: %w", err))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.ReportSessionAmounts(cmd.Context(), session, report, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			summary := fmt.Sprintf("Session %s spent %s over %d messages", session,
				spentLine(api.AmountsOf(written.Session.Amounts)), written.Session.MessageCount)
			if slices.ContainsFunc(written.Warnings, func(w api.WriteEffect) bool { return slices.Contains(usageNotReplaced, w.Code) }) {
				summary = ""
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), summary)
		},
	}
	cmd.Flags().StringVar(&file, "file", "", "The file holding the report, or - for stdin (default stdin)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newSessionsShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "show <session>",
		Short: "Show a session's amounts by kind: in all, in each worklog, and outside them",
		Long: "The amounts are as the session last reported them. A session that has not\n" +
			"reported shows none.",
		Example: "  slate sessions show \"$" + claudeCodeSessionEnv + "\"\n" +
			"  slate sessions show 6b3f0c1e-2d4a-4e8b-9c7d-0a1b2c3d4e51 --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			session, err := client.GetSession(cmd.Context(), args[0])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), session)
			}
			printSessionDetail(cmd.OutOrStdout(), session, time.Now())
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the session as JSON to stdout")
	return cmd
}

func printSessionDetail(out io.Writer, session api.AgentSession, now time.Time) {
	p := gotermstyle.PaletteFor(out)
	_, _ = fmt.Fprintln(out, p.Cyan(session.ID))
	_, _ = fmt.Fprintf(out, "  host:      %s\n", orDash(strValue(session.Host)))
	_, _ = fmt.Fprintf(out, "  seen:      %s\n", localClock(session.FirstSeenTS, now))
	if session.UsageReportedTS == nil {
		_, _ = fmt.Fprintln(out, "  reported:  never")
		return
	}
	_, _ = fmt.Fprintf(out, "  reported:  %s, %d messages\n", localClock(*session.UsageReportedTS, now), session.MessageCount)
	_, _ = fmt.Fprintf(out, "  spent:     %s\n", spentLine(api.AmountsOf(session.Amounts)))
	_, _ = fmt.Fprintf(out, "  outside:   %s\n", spentLine(api.AmountsOf(session.AmountsOutsideWorklogs)))
	if len(session.Spans) > 0 {
		_, _ = fmt.Fprintf(out, "\nWorklogs (%d):\n", len(session.Spans))
		for _, span := range session.Spans {
			_, _ = fmt.Fprintf(out, "  %s  %s\n    %s\n", span.Worklog, spanTimes(span.StartedTS, span.EndedTS, now, "still in it"), spentLine(api.AmountsOf(span.Amounts)))
		}
	}
}

// spentLine names each kind's amount, never a total across them. The API
// leaves a sum null while nothing it covers was reported.
func spentLine(amounts api.Amounts) string {
	switch {
	case amounts == nil:
		return "none reported"
	case len(amounts) == 0:
		return "nothing"
	}
	kinds := spentKinds(amounts)
	parts := make([]string, len(kinds))
	for at, kind := range kinds {
		parts[at] = amountDigits(amounts[kind]) + " " + tokenKindWord(kind)
	}
	return strings.Join(parts, " · ")
}

// amountDigits writes an amount as groupedDigits does, with its fraction to two places where it
// has one. A sum of fractional amounts carries a float's tail, such as 0.6000000000000001.
func amountDigits(amount float64) string {
	whole, fraction, _ := strings.Cut(strconv.FormatFloat(math.Round(amount*100)/100, 'f', -1, 64), ".")
	digits, err := strconv.Atoi(whole)
	if err != nil {
		return whole
	}
	if fraction == "" {
		return groupedDigits(digits)
	}
	return groupedDigits(digits) + "." + fraction
}

func tokenKindWord(kind string) string { return strings.ReplaceAll(kind, "_", " ") }

// spentKinds is each kind the amounts hold: the token kinds in api.TokenKinds' order, then any
// other by name.
func spentKinds(amounts api.Amounts) []string {
	kinds := make([]string, 0, len(amounts))
	for _, kind := range api.TokenKinds {
		if _, ok := amounts[kind]; ok {
			kinds = append(kinds, kind)
		}
	}
	for _, kind := range slices.Sorted(maps.Keys(amounts)) {
		if !slices.Contains(api.TokenKinds, kind) {
			kinds = append(kinds, kind)
		}
	}
	return kinds
}

// kindsThenAmounts names each kind before its amount, never a total across them.
func kindsThenAmounts(amounts api.Amounts, write func(float64) string) string {
	kinds := spentKinds(amounts)
	parts := make([]string, len(kinds))
	for at, kind := range kinds {
		parts[at] = tokenKindWord(kind) + " " + write(amounts[kind])
	}
	return strings.Join(parts, " · ")
}

// groupedDigits writes n with a comma between each group of three digits.
func groupedDigits(n int) string {
	digits := strconv.Itoa(n)
	sign := ""
	if strings.HasPrefix(digits, "-") {
		sign, digits = "-", digits[1:]
	}
	var b strings.Builder
	for i, d := range digits {
		if i > 0 && (len(digits)-i)%3 == 0 {
			b.WriteByte(',')
		}
		b.WriteRune(d)
	}
	return sign + b.String()
}
