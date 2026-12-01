package cli

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"math"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"
	"golang.org/x/term"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transcript"
)

var usageNotReplaced = []string{"usage_unchanged", "usage_stale"}

var sessionHints = []string{
	"A session slate has not seen appears once it reports: slate sessions report --transcript <path>",
	"Show what a session spent: slate sessions show <session>",
}

func newSessionsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "sessions",
		Short: "Report and read what each agent session spent, by kind, split across the worklogs it joined",
		Long: "A session's spending is amounts by kind, such as a Claude Code session's four\n" +
			"token kinds: uncached input, cache write, cache read and output. `report` reads\n" +
			"a Claude Code session's transcript and its subagents', and sends each model\n" +
			"message's tokens as one moment's amounts. slate puts each moment in the worklog\n" +
			"span the session was in when it was spent, and keeps the rest as the session's\n" +
			"alone. A report replaces the one before, so a session reports at every turn and\n" +
			"at its end and counts nothing twice. The weights in force weigh each kind into\n" +
			"one cost, and a kind they leave out counts 0 and warns.\n" +
			"\n" +
			"`show` prints a session's amounts in all, in each worklog, and outside them.\n" +
			"`slate worklogs show` prints a worklog's.",
		Example: "  slate sessions show \"$" + claudeCodeSessionEnv + "\"  this session's tokens, by worklog\n" +
			"  slate sessions report >/dev/null               from a Claude Code hook, at every turn",
	})
	goclikit.WithRecoveryHints(cmd, sessionHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading, goclikit.WithRecoveryHints(newSessionsShowCommand(), sessionHints...))...)
	cmd.AddCommand(inGroup(groupChanging, newSessionsReportCommand())...)
	return cmd
}

// hookEvent is what Claude Code hands a hook on stdin that report reads.
type hookEvent struct {
	SessionID      string `json:"session_id"`
	TranscriptPath string `json:"transcript_path"`
}

func newSessionsReportCommand() *cobra.Command {
	var (
		asJSON bool
		path   string
	)
	cmd := &cobra.Command{
		Use:   "report [--transcript <path>]",
		Short: "Report a session's tokens by kind from its transcript, replacing its last report",
		Long: "Reads every model message the session's transcript and its subagents' hold,\n" +
			"counted once each, and sends their tokens by kind as amounts. A message's lines\n" +
			"repeat its usage, so each counts once by its id, at the figure with the most\n" +
			"output. An API released before amounts takes the same tokens on its usage route.\n" +
			"\n" +
			"Run as a Claude Code hook, it reads the session_id and transcript_path every\n" +
			"hook is handed on stdin. Run by hand, --transcript names the file, and the\n" +
			"session is the file's name. Reporting the same messages again changes nothing\n" +
			"and warns.",
		Example: "  slate sessions report --transcript ~/.claude/projects/-home-me-src-app/<session>.jsonl\n" +
			"  # A SessionEnd or Stop hook in ~/.claude/settings.json:\n" +
			"  #   {\"type\": \"command\", \"command\": \"slate sessions report >/dev/null\", \"timeout\": 30}",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeSessionsWrite),
		RunE: func(cmd *cobra.Command, _ []string) error {
			session, transcriptPath, err := sessionToReport(cmd.InOrStdin(), path)
			if err != nil {
				return err
			}
			messages, err := transcript.SessionMessages(transcriptPath)
			if path == "" && errors.Is(err, fs.ErrNotExist) {
				// A CLI subcommand such as `claude mcp list` ends a hooked session that wrote no transcript.
				return nil
			}
			if err != nil {
				return fmt.Errorf("read the transcript of session %s: %w", session, err)
			}
			var host *string
			if name, err := os.Hostname(); err == nil {
				host = nonEmpty(name)
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.ReportSessionAmounts(cmd.Context(), session, momentsReport(host, messages), issueZone())
			if noRouteFor(err) {
				// An API released before amounts has no amounts route, so the report goes as tokens.
				written, err = client.ReportSessionUsage(cmd.Context(), session, usageReport(host, messages), issueZone())
			}
			if err != nil {
				return handleArgumentAPIError(err)
			}
			summary := fmt.Sprintf("Session %s spent %s over %d messages", session,
				spentLine(written.Session.Amounts, written.Session.Tokens), written.Session.MessageCount)
			if slices.ContainsFunc(written.Warnings, func(w api.WriteEffect) bool { return slices.Contains(usageNotReplaced, w.Code) }) {
				summary = ""
			}
			return reportWrite(cmd, asJSON, written, written.WriteEffects, summary)
		},
	}
	cmd.Flags().StringVar(&path, "transcript", "", "The session's transcript, <session>.jsonl (default: the hook event on stdin)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

// momentsReport sends each message's four token kinds as its amounts, zero
// included.
func momentsReport(host *string, messages []transcript.Message) api.SessionAmountsReport {
	report := api.SessionAmountsReport{Host: host, Moments: make([]api.MomentAmounts, 0, len(messages))}
	for _, m := range messages {
		tokens := api.Tokens(m.Tokens)
		amounts := make(api.Amounts, len(api.TokenKinds))
		for at, kind := range api.TokenKinds {
			amounts[kind] = float64(tokens.ByKind()[at])
		}
		report.Moments = append(report.Moments, api.MomentAmounts{
			Key: m.Key, SpentTS: m.WrittenAt, Model: nonEmpty(m.Model), Subagent: nonEmpty(m.Subagent), Amounts: amounts,
		})
	}
	return report
}

// usageReport is the report an API released before amounts takes.
func usageReport(host *string, messages []transcript.Message) api.SessionUsageReport {
	report := api.SessionUsageReport{Host: host, Messages: make([]api.MessageTokens, 0, len(messages))}
	for _, m := range messages {
		report.Messages = append(report.Messages, api.MessageTokens{
			Key: m.Key, WrittenTS: m.WrittenAt, Model: nonEmpty(m.Model), Subagent: nonEmpty(m.Subagent), Tokens: api.Tokens(m.Tokens),
		})
	}
	return report
}

// sessionToReport is the session and its transcript: the file --transcript
// names, else the hook event on stdin, which a terminal never carries.
func sessionToReport(stdin io.Reader, path string) (session, transcriptPath string, err error) {
	if path != "" {
		return strings.TrimSuffix(filepath.Base(path), ".jsonl"), path, nil
	}
	if f, ok := stdin.(*os.File); ok && term.IsTerminal(int(f.Fd())) {
		return "", "", goclikit.UsageError(errors.New("pass --transcript, or run it as a Claude Code hook, which hands it the session on stdin"))
	}
	var event hookEvent
	if err := json.NewDecoder(stdin).Decode(&event); err != nil {
		return "", "", goclikit.UsageError(fmt.Errorf("read the hook event on stdin: %w", err))
	}
	if event.SessionID == "" || event.TranscriptPath == "" {
		return "", "", goclikit.UsageError(errors.New("the hook event on stdin names no session_id and transcript_path"))
	}
	return event.SessionID, event.TranscriptPath, nil
}

func newSessionsShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "show <session>",
		Short: "Show a session's amounts by kind: in all, in each worklog, and outside them",
		Long: "The amounts are as the session last reported them. A session that has not\n" +
			"reported shows none. --json carries each sum's tokens beside its amounts.",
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
	_, _ = fmt.Fprintf(out, "  spent:     %s\n", spentLine(session.Amounts, session.Tokens))
	_, _ = fmt.Fprintf(out, "  outside:   %s\n", spentLine(session.AmountsOutsideWorklogs, session.TokensOutsideWorklogs))
	if len(session.Spans) > 0 {
		_, _ = fmt.Fprintf(out, "\nWorklogs (%d):\n", len(session.Spans))
		for _, span := range session.Spans {
			_, _ = fmt.Fprintf(out, "  %s  %s\n    %s\n", span.Worklog, spanTimes(span.StartedTS, span.EndedTS, now, "still in it"), spentLine(span.Amounts, span.Tokens))
		}
	}
}

// reportedTokens is tokensLine for a sum the API leaves null while no
// message it covers was reported.
func reportedTokens(t *api.Tokens) string {
	if t == nil {
		return "none reported"
	}
	return tokensLine(*t)
}

// spentLine names each kind's amount, never a total across them. The API
// leaves a sum null while nothing it covers was reported, and an API released
// before amounts sends only tokens.
func spentLine(amounts api.Amounts, tokens *api.Tokens) string {
	switch {
	case amounts == nil:
		return reportedTokens(tokens)
	case len(amounts) == 0:
		return "nothing"
	}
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

// tokensLine names each kind's count, never a total across them.
func tokensLine(t api.Tokens) string {
	return countsThenKinds(mapped(t.ByKind(), groupedDigits))
}

// estimateLine names each kind's estimate as tokensLine does, with a dash for
// a kind not estimated.
func estimateLine(e api.TokenEstimate) string {
	return countsThenKinds(mapped(e.ByKind(), countOrDash))
}

func tokenKindWord(kind string) string { return strings.ReplaceAll(kind, "_", " ") }

// countsThenKinds takes one count per kind, in api.TokenKinds' order.
func countsThenKinds(counts []string) string {
	parts := make([]string, len(counts))
	for at, count := range counts {
		parts[at] = count + " " + tokenKindWord(api.TokenKinds[at])
	}
	return strings.Join(parts, " · ")
}

func kindsThenCounts(counts []string) string {
	parts := make([]string, len(counts))
	for at, count := range counts {
		parts[at] = tokenKindWord(api.TokenKinds[at]) + " " + count
	}
	return strings.Join(parts, " · ")
}

func mapped[T any](values []T, write func(T) string) []string {
	written := make([]string, len(values))
	for at, value := range values {
		written[at] = write(value)
	}
	return written
}

func countOrDash(n *int) string {
	if n == nil {
		return "—"
	}
	return groupedDigits(*n)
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
