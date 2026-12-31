package cli

import (
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// upkeepHints point a command meeting a 404 at the passes that exist.
var upkeepHints = []string{
	"List the passes by their ids: slate upkeep list",
	"See which API slate is pointed at: slate auth status",
}

func newUpkeepCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "upkeep",
		Short: "Run an upkeep pass over the changes since the last one, and read or undo what passes wrote",
		Long: "An upkeep pass reads every change since the last finished pass, once. slate\n" +
			"computes what needs no judgment: plans that change the same paths, likely\n" +
			"duplicates, numbers named without an edge, clusters of free issues, and the\n" +
			"records due for a check. An agent judges each with slate's ordinary commands.\n" +
			"\n" +
			"A runner reads `pending`, opens a pass with `run` when something waits, and sets\n" +
			"SLATE_UPKEEP_PASS to its id for the agent. Every request slate sends then carries\n" +
			"the Slate-Upkeep-Pass header, so each write is stamped with the pass and renews\n" +
			"its lease. The agent settles a finding by writing to one of its records,\n" +
			"or with `leave` where nothing needs writing. A due finding settles only once\n" +
			"its record is checked, closed or accepted. The runner then runs `finish`.\n" +
			"\n" +
			"The brief also lists each slot with no benefit judged that a change touched, for\n" +
			"the agent to judge with --benefit-per-week and --benefit-reason. `finish` places\n" +
			"each open slot whose score moved past the weights' replace threshold.\n" +
			"\n" +
			"A pass never writes a field a person changed back after a pass wrote it, nor a\n" +
			"record another holder's live claim holds. `undo` writes back each value a pass\n" +
			"wrote where the field still holds it, and names the rest.",
		Example: "  slate upkeep pending\n" +
			"  slate upkeep run --json > brief.json\n" +
			"  slate upkeep run --unscored 20\n" +
			"  SLATE_UPKEEP_PASS=12 slate issues edit 57 --path src/a.py\n" +
			"  slate upkeep leave 12 31 32 --note \"they fix different bugs\"\n" +
			"  slate upkeep finish 12\n" +
			"  slate upkeep undo 12",
	})
	goclikit.WithRecoveryHints(cmd, upkeepHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading,
		newUpkeepPendingCommand(),
		newUpkeepShowCommand(),
		newUpkeepListCommand(),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		newUpkeepRunCommand(),
		newUpkeepLeaveCommand(),
		newUpkeepRenewCommand(),
		newUpkeepFinishCommand(),
		newUpkeepUndoCommand(),
	)...)
	return cmd
}

// passArg reads a pass id, with or without a leading #.
func passArg(raw string) (int, error) {
	id, err := strconv.Atoi(strings.TrimPrefix(raw, "#"))
	if err != nil || id < 1 {
		return 0, goclikit.UsageError(fmt.Errorf("%q is no pass id; `slate upkeep list` names each", raw))
	}
	return id, nil
}

func newUpkeepPendingCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "pending",
		Short: "Say whether a pass is due: the records waiting, and since when",
		Long: "A pass has work once 20 records wait, or once one has waited 12 hours. A waiting\n" +
			"record is one that is due a check, or one that a change reached. A due record\n" +
			"that two passes left unsettled is set aside for a day.\n" +
			"\n" +
			"A change counts only as a write to the fields and edges a brief reads. Worklogs,\n" +
			"sessions and a pass's own writes never count. A claim counts only once it\n" +
			"stops holding an unscored slot, as claims_ended, because the last pass may\n" +
			"have been refused that slot's judgment. A pass open under a live lease reads as nothing to do,\n" +
			"so a second runner starts no agent. The watermark's age is how long the oldest\n" +
			"committed change has waited behind a transaction still open.\n" +
			"\n" +
			"Two counts leave waiting alone, because neither needs an agent. Rescorings\n" +
			"counts the benefits judged outside a pass and the weights files applied since\n" +
			"the last pass. A runner places those slots again with `run` then `finish`, and\n" +
			"no agent between. Unscored counts the open slots with no benefit judged in the\n" +
			"cost unit in force, and `run --unscored` backfills them.",
		Example:     "  slate upkeep pending\n  slate upkeep pending --json | jq .waiting",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			pending, err := client.GetUpkeepPending(cmd.Context(), issueZone())
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), pending)
			}
			printUpkeepPending(cmd.OutOrStdout(), pending, time.Now())
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output what waits as JSON to stdout")
	return cmd
}

func printUpkeepPending(out io.Writer, pending api.UpkeepPending, now time.Time) {
	verdict := "no pass is due"
	if pending.Waiting {
		verdict = "a pass has work"
	}
	oldest := ""
	if pending.WaitingSince != nil {
		oldest = ", the oldest for " + humanAge(now.Sub(*pending.WaitingSince))
	}
	_, _ = fmt.Fprintf(out, "%s: %d %s waiting%s\n", verdict,
		pending.WaitingRecords, plural(pending.WaitingRecords, "record", "records"), oldest)
	_, _ = fmt.Fprintf(out, "%d %s, %d %s, %d due\n",
		pending.Changes, plural(pending.Changes, "change", "changes"), pending.Filings, plural(pending.Filings, "filing", "filings"), pending.Due)
	if pending.ClaimsEnded > 0 {
		_, _ = fmt.Fprintf(out, "%d unscored %s let go by a claim since the last pass\n",
			pending.ClaimsEnded, plural(pending.ClaimsEnded, "slot", "slots"))
	}
	if pending.Unscored > 0 {
		_, _ = fmt.Fprintf(out, "%d %s with no benefit judged; `slate upkeep run --unscored <n>` backfills them\n",
			pending.Unscored, plural(pending.Unscored, "slot", "slots"))
	}
	if pending.Pathless > 0 {
		_, _ = fmt.Fprintf(out, "%d open %s naming no paths; `slate upkeep run --pathless <n>` raises them\n",
			pending.Pathless, plural(pending.Pathless, "issue", "issues"))
	}
	if pending.Pursuitless > 0 {
		_, _ = fmt.Fprintf(out, "%d %s reaching no pursuit; `slate upkeep run --pursuitless <n>` raises them\n",
			pending.Pursuitless, plural(pending.Pursuitless, "idea or free issue", "ideas and free issues"))
	}
	if pending.Rescorings > 0 {
		_, _ = fmt.Fprintf(out, "%d %s to place; a pass run then finished with no agent places them\n",
			pending.Rescorings, plural(pending.Rescorings, "rescoring", "rescorings"))
	}
	if pending.OpenPass != nil {
		open := pending.OpenPass
		_, _ = fmt.Fprintf(out, "pass %d is open, held by %s until %s\n", open.ID, open.OpenedBy, open.LeaseUntilTS.Local().Format("15:04 MST"))
	}
	_, _ = fmt.Fprintf(out, "watermark %s behind\n", humanAge(time.Duration(pending.WatermarkAgeSeconds*float64(time.Second))))
}

// humanAge is a duration as its largest whole unit.
func humanAge(d time.Duration) string {
	switch {
	case d >= time.Hour:
		return fmt.Sprintf("%dh", int(d.Hours()))
	case d >= time.Minute:
		return fmt.Sprintf("%dm", int(d.Minutes()))
	default:
		return fmt.Sprintf("%ds", int(d.Seconds()))
	}
}

// maxBacklogAsked is the most records one run may ask a backlog for, as the API caps each.
const maxBacklogAsked = 1000

func newUpkeepRunCommand() *cobra.Command {
	var (
		asJSON bool
		asked  api.UpkeepBacklogs
	)
	cmd := &cobra.Command{
		Use:   "run [--unscored <n>] [--pathless <n>] [--pursuitless <n>]",
		Short: "Open the one upkeep pass and print its brief",
		Long: "Opens a pass over the changes since the last finished one and prints what its\n" +
			"agent reads: the findings owed from before, the changes, the findings slate\n" +
			"computed, and the fields and records held. A pass already open under a live\n" +
			"lease is refused, naming it. One whose lease lapsed is abandoned first, with a\n" +
			"warning, and this pass counts its writes. --json prints the brief alone.\n" +
			"\n" +
			"The brief lists each slot with no benefit judged that a change touched. A slot\n" +
			"is an active initiative, an idea, or an issue in no active initiative. --unscored\n" +
			"adds up to n more, head of today's order first, so a backfill judges the work\n" +
			"nearest the front before the rest.\n" +
			"\n" +
			"--pathless raises a missing_paths finding on up to n more open issues naming no\n" +
			"paths, and --pursuitless a no_pursuit finding on up to n more ideas, or issues in\n" +
			"no initiative, reaching no pursuit, head of today's order first. Each skips a\n" +
			"record a finding of its kind named before, and counts that kind's owed findings\n" +
			"against n, so a pass that settled none adds none.\n" +
			"\n" +
			"The brief also lists ideas to size from their descriptions: each one whose\n" +
			"description changed since its size was judged, then each one never sized. A\n" +
			"pass opens whether or not anything waits.",
		Example:     "  slate upkeep run\n  slate upkeep run --unscored 20\n  slate upkeep run --pathless 5 --pursuitless 5\n  slate upkeep run --json | jq .upkeep_pass.id",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeUpkeepRun),
		RunE: func(cmd *cobra.Command, _ []string) error {
			for flag, n := range map[string]int{"unscored": asked.Unscored, "pathless": asked.Pathless, "pursuitless": asked.Pursuitless} {
				if n < 0 || n > maxBacklogAsked {
					return goclikit.UsageError(fmt.Errorf("--%s %d: ask for 0 to %d", flag, n, maxBacklogAsked))
				}
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			opened, err := client.OpenUpkeepPass(cmd.Context(), issueZone(), asked)
			if err != nil {
				return handleAPIError(err)
			}
			for _, warning := range opened.Warnings {
				_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Warning: "+warning.Message)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), opened.Brief)
			}
			printUpkeepBrief(cmd.OutOrStdout(), opened.Brief)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the brief as JSON to stdout")
	cmd.Flags().IntVar(&asked.Unscored, "unscored", 0, fmt.Sprintf("List up to n more unscored slots, head of today's order first (0 to %d)", maxBacklogAsked))
	cmd.Flags().IntVar(&asked.Pathless, "pathless", 0, fmt.Sprintf("Raise up to n more issues naming no paths, head of today's order first (0 to %d)", maxBacklogAsked))
	cmd.Flags().IntVar(&asked.Pursuitless, "pursuitless", 0, fmt.Sprintf("Raise up to n more ideas and free issues reaching no pursuit, head of today's order first (0 to %d)", maxBacklogAsked))
	return cmd
}

func printUpkeepBrief(out io.Writer, brief api.UpkeepBrief) {
	pass := brief.UpkeepPass
	_, _ = fmt.Fprintf(out, "pass %d · read %d %s on %d %s · lease until %s\n",
		pass.ID, brief.ChangesRead, plural(brief.ChangesRead, "change", "changes"),
		len(brief.Changes), plural(len(brief.Changes), "record", "records"), pass.LeaseUntilTS.Local().Format("15:04 MST"))
	_, _ = fmt.Fprintf(out, "export SLATE_UPKEEP_PASS=%d\n", pass.ID)
	if pass.Restored {
		_, _ = fmt.Fprintln(out, "The trail was restored since the last pass, so this one reads from the new epoch's start.")
	}
	printFindings(out, "owed from before", brief.Owed)
	_, _ = fmt.Fprintln(out, "\nchanges")
	for _, change := range brief.Changes {
		number, title := "-", ""
		if change.Number != nil {
			number = "#" + strconv.Itoa(*change.Number)
		}
		if change.Title != nil {
			title = *change.Title
		}
		filed := ""
		if change.Filed {
			filed = " filed"
		}
		_, _ = fmt.Fprintf(out, "  %s%s %s · %s by %s\n", number, filed, title, strings.Join(change.Fields, ", "), strings.Join(change.Writers, ", "))
	}
	kind := ""
	for _, finding := range brief.Findings {
		if finding.Kind != kind {
			kind = finding.Kind
			_, _ = fmt.Fprintf(out, "\n%s\n", strings.ReplaceAll(kind, "_", " "))
		}
		_, _ = fmt.Fprintf(out, "  %d  %s\n", finding.ID, finding.Summary)
	}
	if len(brief.HeldByPerson) > 0 {
		_, _ = fmt.Fprintln(out, "\nheld by a person: leave these fields")
		for _, held := range brief.HeldByPerson {
			_, _ = fmt.Fprintf(out, "  #%d %s, written by %s\n", held.Number, held.Field, held.WrittenBy)
		}
	}
	if len(brief.HeldByClaim) > 0 {
		_, _ = fmt.Fprintln(out, "\nheld by a claim: leave these records")
		for _, held := range brief.HeldByClaim {
			_, _ = fmt.Fprintf(out, "  #%d held by %s until %s\n", held.Number, held.Holder, held.ExpiresTS.Local().Format("15:04 MST"))
		}
	}
	printUnscored(out, brief.Unscored, brief.CostUnit)
	printUnsized(out, brief.Unsized)
	if brief.MoreWaiting > 0 {
		_, _ = fmt.Fprintf(out, "\n%d more changes wait for the next pass\n", brief.MoreWaiting)
	}
}

// printUnscored lists each slot the agent judges a benefit for, with why the brief lists it.
func printUnscored(out io.Writer, slots []api.UnscoredSlot, unit string) {
	if len(slots) == 0 {
		return
	}
	_, _ = fmt.Fprintf(out, "\nunscored: judge each one's benefit per week in %s, with --benefit-per-week and --benefit-reason\n", unit)
	for _, slot := range slots {
		title, judged := "", ""
		if slot.Title != nil {
			title = *slot.Title
		}
		if slot.Judged {
			judged = " · judged"
		}
		_, _ = fmt.Fprintf(out, "  #%d %s %s · %s%s\n", slot.Number, slot.Kind, title, slot.ListedBecause, judged)
	}
}

// printUnsized lists each idea the agent sizes from its description, with why the brief lists it.
func printUnsized(out io.Writer, ideas []api.UnsizedIdea) {
	if len(ideas) == 0 {
		return
	}
	_, _ = fmt.Fprintln(out, "\nunsized: judge how many issues each one's work would take, with slate ideas size")
	for _, idea := range ideas {
		title, sized := "", ""
		if idea.Title != nil {
			title = *idea.Title
		}
		if idea.Sized {
			sized = " · sized"
		}
		_, _ = fmt.Fprintf(out, "  #%d %s · %s%s\n", idea.Number, title, strings.ReplaceAll(string(idea.ListedBecause), "_", " "), sized)
	}
}

func printFindings(out io.Writer, heading string, findings []api.UpkeepFinding) {
	if len(findings) == 0 {
		return
	}
	_, _ = fmt.Fprintf(out, "\n%s\n", heading)
	for _, finding := range findings {
		_, _ = fmt.Fprintf(out, "  %d  %s\n", finding.ID, finding.Summary)
	}
}

func newUpkeepLeaveCommand() *cobra.Command {
	var (
		note   string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "leave <pass> <finding>...",
		Short: "Settle findings the agent judged need no write, so no later brief carries them",
		Long: "The agent's verb, under the pass its client opened. Each finding settles as\n" +
			"left, with --note saying why. A finding settled before is refused, and so is\n" +
			"a due finding, which needs `slate checks add`. Leaving renews the pass's\n" +
			"lease.",
		Example:     "  slate upkeep leave 12 31 32 --note \"they fix different bugs\"",
		Args:        cobra.MinimumNArgs(2),
		Annotations: scopesForService(scopeUpkeepRun),
		RunE: func(cmd *cobra.Command, args []string) error {
			pass, err := passArg(args[0])
			if err != nil {
				return err
			}
			findings := make([]int, 0, len(args)-1)
			for _, raw := range args[1:] {
				id, err := strconv.Atoi(raw)
				if err != nil || id < 1 {
					return goclikit.UsageError(fmt.Errorf("%q is no finding id; the brief names each", raw))
				}
				findings = append(findings, id)
			}
			var notePtr *string
			if note != "" {
				notePtr = &note
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			left, err := client.LeaveUpkeepFindings(cmd.Context(), pass, findings, notePtr)
			if err != nil {
				return handleAPIError(err)
			}
			return reportWrite(cmd, asJSON, left, api.Effects(left.SideEffects, left.Warnings), fmt.Sprintf("Left %d findings under pass %d.", len(left.Left), pass))
		},
	}
	cmd.Flags().StringVar(&note, "note", "", "Why the findings need no write")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newUpkeepRenewCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "renew <pass>",
		Short:       "Move an open pass's lease on, as each stamped write does",
		Example:     "  slate upkeep renew 12",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeUpkeepRun),
		RunE: func(cmd *cobra.Command, args []string) error {
			pass, err := passArg(args[0])
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			renewed, err := client.RenewUpkeepPass(cmd.Context(), pass)
			if err != nil {
				return handleAPIError(err)
			}
			summary := fmt.Sprintf("Pass %d holds its lease until %s.", pass, renewed.UpkeepPass.LeaseUntilTS.Local().Format("15:04 MST"))
			return reportWrite(cmd, asJSON, renewed, api.Effects(renewed.SideEffects, renewed.Warnings), summary)
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newUpkeepFinishCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "finish <pass>",
		Short: "End a pass, settle each finding its writes reached, and print what it did",
		Long: "The runner's verb, once its agent exits. The cursor moves to the pass's end, so\n" +
			"the next pass reads only what came after. A finding the pass's writes reached\n" +
			"settles as written. A due finding settles as written only once its record is\n" +
			"checked, closed or accepted. One neither written nor left stays owed, and heads\n" +
			"the next brief. A pass no longer open is refused, naming who ended it and how.\n" +
			"\n" +
			"The finish then writes a first estimate for each open record that has none,\n" +
			"such as one created before slate estimated records. It estimates again each\n" +
			"open issue whose latest estimate lacks the largest-session percentiles that\n" +
			"the size gate reads, and an estimated line counts both. It places each open\n" +
			"slot whose effective score moved more than\n" +
			"the weights' replace_threshold from where it was placed, stamped with the pass.\n" +
			"A judgment or a placement alone settles no finding.\n" +
			"\n" +
			"Once the finish commits, it fits the estimate's constants where none was fitted,\n" +
			"where the newest set is a week old, or where the weights changed since it. That\n" +
			"fit runs under slate.upkeep.run, as `slate estimate-params fit` describes, and an\n" +
			"estimate fit line says how it ended. Each warning the finish answers, such as a\n" +
			"failed fit, prints on stderr.",
		Example:     "  slate upkeep finish 12\n  slate upkeep finish 12 --json | jq .summary.lines",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeUpkeepRun),
		RunE: func(cmd *cobra.Command, args []string) error {
			pass, err := passArg(args[0])
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			finished, err := client.FinishUpkeepPass(cmd.Context(), pass)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), finished)
			}
			for _, warning := range finished.Warnings {
				_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Warning: "+warning.Message)
			}
			printUpkeepSummary(cmd.OutOrStdout(), finished.Summary)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the summary and its effects as JSON to stdout")
	return cmd
}

// printUpkeepSummary is a pass as its notification reads: one line of counts, a
// line per write a person meets, and the command undoing it.
func printUpkeepSummary(out io.Writer, summary api.UpkeepSummary) {
	pass := summary.UpkeepPass
	_, _ = fmt.Fprintf(out, "slate upkeep · pass %d · %s · read %d %s · wrote %d · %d owed\n",
		pass.ID, pass.State, summary.ChangesRead, plural(summary.ChangesRead, "change", "changes"), len(summary.Writes), len(summary.Owed))
	width := 0
	for _, line := range summary.Lines {
		width = max(width, len(line.Label))
	}
	for _, line := range summary.Lines {
		_, _ = fmt.Fprintf(out, "  %-*s  %s\n", width, line.Label, line.Text)
	}
	_, _ = fmt.Fprintf(out, "undo: %s\n", summary.Undo)
}

func newUpkeepUndoCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "undo <pass>",
		Short: "Write back each value an ended pass wrote, where the field still holds it",
		Long: "A person's verb, which no service scope reaches. A field changed since the pass\n" +
			"stays as it is, and the answer names it. An edge the pass added is removed, and\n" +
			"one it removed returns. A fold moves its issues back, and its answer names each\n" +
			"kind of row that returns, stays with the target, or went with the fold. A comment\n" +
			"or a check has no undo. Each field written back is held against every later\n" +
			"pass, as a person's own reversal is. A placement stays as it is, and the next\n" +
			"finish places the slot again from what the undo wrote back.",
		Example:     "  slate upkeep undo 12",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			pass, err := passArg(args[0])
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			undone, err := client.UndoUpkeepPass(cmd.Context(), pass)
			if err != nil {
				return handleAPIError(err)
			}
			return reportWrite(cmd, asJSON, undone, api.Effects(undone.SideEffects, undone.Warnings), fmt.Sprintf("Undid pass %d.", pass))
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output each field the undo reached as JSON to stdout")
	return cmd
}

func newUpkeepShowCommand() *cobra.Command {
	var asJSON, brief bool
	cmd := &cobra.Command{
		Use:   "show <pass>",
		Short: "Show what a pass wrote and every finding it found, carried or settled",
		Long: "--brief reads an open pass's brief again, as `slate upkeep run` printed it.\n" +
			"A pass no longer open has no brief to read.",
		Example:     "  slate upkeep show 12\n  slate upkeep show 12 --brief --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			pass, err := passArg(args[0])
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if brief {
				read, err := client.GetUpkeepBrief(cmd.Context(), pass, issueZone())
				if err != nil {
					return handleAPIError(err)
				}
				if asJSON {
					return encodeJSON(cmd.OutOrStdout(), read)
				}
				printUpkeepBrief(cmd.OutOrStdout(), read)
				return nil
			}
			shown, err := client.GetUpkeepPass(cmd.Context(), pass)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), shown)
			}
			printUpkeepSummary(cmd.OutOrStdout(), shown.Summary)
			for _, finding := range shown.Findings {
				_, _ = fmt.Fprintf(cmd.OutOrStdout(), "  %d  %-7s %s\n", finding.ID, finding.State, finding.Summary)
			}
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the pass as JSON to stdout")
	cmd.Flags().BoolVar(&brief, "brief", false, "Read an open pass's brief again")
	return cmd
}

func newUpkeepListCommand() *cobra.Command {
	var (
		asJSON bool
		limit  int
	)
	cmd := &cobra.Command{
		Use:         "list",
		Short:       "List the passes, the newest first, each with its state and what it wrote",
		Example:     "  slate upkeep list\n  slate upkeep list -n 5 --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			passes, err := client.ListUpkeepPasses(cmd.Context(), limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), passes)
			}
			if len(passes) == 0 {
				_, _ = fmt.Fprintln(cmd.OutOrStdout(), "No upkeep passes. `slate upkeep pending` says whether one has work.")
				return nil
			}
			for _, pass := range passes {
				ended := "-"
				if pass.EndedBy != nil {
					ended = *pass.EndedBy
				}
				undone := ""
				if pass.UndoneTS != nil {
					undone = " · undone"
				}
				_, _ = fmt.Fprintf(cmd.OutOrStdout(), "%d  %-9s %s  wrote %d · %d owed · by %s, ended by %s%s\n",
					pass.ID, pass.State, pass.OpenedTS.Local().Format("2006-01-02 15:04"), pass.Writes, pass.Owed, pass.OpenedBy, ended, undone)
			}
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the passes as JSON to stdout")
	addLimitFlag(cmd, &limit)
	return cmd
}
