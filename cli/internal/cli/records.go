package cli

import (
	"fmt"
	"io"
	"slices"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// The ways to find a record after a 404, whatever its kind.
const (
	anyRecordHint = "Any record by its number, whatever its kind: slate show <number>"
	searchHint    = "Search every kind by number, title or description: slate search <words>"
)

// recordShown is `slate show <number> --json`: the kind, the number, and the
// JSON that kind's own show prints.
type recordShown struct {
	Kind   string `json:"kind"`
	Number int    `json:"number"`
	Record any    `json:"record"`
}

// worklogShown is `slate show <number>.<seq> --json`. A worklog is not a
// record, so its envelope names it by the name it is read back with, and
// record.record_number holds the record it sits under.
type worklogShown struct {
	Kind   string      `json:"kind"`
	Name   string      `json:"name"`
	Record api.Worklog `json:"record"`
}

func newShowCommand() *cobra.Command {
	var (
		asJSON      bool
		changeCount int
	)
	cmd := &cobra.Command{
		Use:        "show <number>",
		SuggestFor: []string{"get", "view", "record", "records"},
		Short:      "Show the idea, initiative, issue, pursuit or worklog a number names",
		Long: "Ideas, initiatives, issues and pursuits share one number sequence, so a\n" +
			"number names one record whatever its kind. A worklog is named under its\n" +
			"record's number, so 412.2 is the second worklog on #412. It prints what that\n" +
			"kind's own show prints: `slate show 412` and `slate issues show 412` read the\n" +
			"same. An issue, initiative or idea shows its score, each factor with its\n" +
			"weight, its payback band, and its cost estimate. A record's show ends with its\n" +
			"latest changes, newest first: each write to the record and to the rows hanging\n" +
			"off it.",
		Example:     "  slate show 412\n  slate show '#1501' --json\n  slate show 412.2",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			out, now := cmd.OutOrStdout(), time.Now()
			if name := strings.TrimPrefix(args[0], "#"); isWorklogName(name) {
				worklog, err := client.GetWorklog(cmd.Context(), name)
				if err != nil {
					return handleArgumentAPIError(err)
				}
				if asJSON {
					return encodeJSON(out, worklogShown{Kind: recordKindWorklog, Name: worklog.Name, Record: worklog})
				}
				if worklog.Name != name {
					_, _ = fmt.Fprintf(out, "Worklog %s is now %s.\n", name, worklog.Name)
				}
				printWorklogDetail(out, worklog, now)
				return nil
			}
			record, err := client.GetRecord(cmd.Context(), args[0], issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if line := leadsToLine(args[0], record); line != "" && !asJSON {
				_, _ = fmt.Fprintln(out, line)
			}
			changes, err := readChanges(cmd, client, record.Number, changeCount, asJSON)
			if err != nil {
				return err
			}
			defer noteChanges(cmd, changes)
			shown := recordShown{Kind: record.Kind, Number: record.Number}
			scoring := recordScoring{Score: record.Score, Estimate: record.Estimate}
			var print func()
			switch record.Kind {
			case api.RecordKindIdea:
				shown.Record = ideaShown{IdeaDetail: *record.Idea, recordScoring: scoring, Changes: changes}
				print = func() {
					printIdeaDetail(out, *record.Idea, now)
					printScoring(out, scoring)
					printChanges(out, changes, now)
				}
			case api.RecordKindInitiative:
				initiative, err := readInitiativeIssues(cmd, client, *record.Initiative)
				if err != nil {
					return err
				}
				initiative.Changes = changes
				initiative.recordScoring = scoring
				shown.Record = initiative
				print = func() { printInitiativeShown(cmd, initiative) }
			case api.RecordKindIssue:
				shown.Record = issueShown{IssueDetail: *record.Issue, recordScoring: scoring, Changes: changes}
				print = func() {
					printIssueDetail(out, *record.Issue, now)
					printScoring(out, scoring)
					printChanges(out, changes, now)
				}
			case api.RecordKindPursuit:
				pursuit := readPursuitShown(cmd, client, *record.Pursuit)
				defer noteInitiativeRows(cmd, pursuit)
				pursuit.Changes = changes
				shown.Record = pursuit
				print = func() { printPursuitShown(out, pursuit, now) }
			default:
				return fmt.Errorf("#%d is of kind %q, which slate show cannot print", record.Number, record.Kind)
			}
			if asJSON {
				return encodeJSON(out, shown)
			}
			print()
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the kind, the number and the record as JSON to stdout")
	addChangesFlag(cmd, &changeCount)
	return goclikit.WithRecoveryHints(cmd, searchHint, worklogHints[0])
}

// leadsToLine says which retired number a read followed to the record, or
// nothing where the number asked for is the record's own.
func leadsToLine(asked string, record api.Record) string {
	number, err := strconv.Atoi(strings.TrimPrefix(asked, "#"))
	if err != nil || number == record.Number {
		return ""
	}
	from := api.RedirectOf(record.Parts().RedirectedFrom, number)
	if from == nil || from.Sentence == "" {
		return fmt.Sprintf("#%d leads to #%d.", number, record.Number)
	}
	return from.Sentence + "."
}

// recordKindWorklog is the kind `slate show --json` names for a worklog, which
// is not a record but is named under one.
const recordKindWorklog = "worklog"

func isWorklogName(s string) bool {
	number, seq, found := strings.Cut(s, ".")
	return found && isItemNumber(number) && isItemNumber(seq)
}

func newSearchCommand() *cobra.Command {
	var (
		kind   string
		asJSON bool
		limit  int
	)
	cmd := &cobra.Command{
		Use:        "search <words>...",
		SuggestFor: []string{"find", "grep"},
		Short:      "Find ideas, initiatives, issues and pursuits by number, title or description",
		Long: "Every word must appear in the title, the description or an initiative's or\n" +
			"a pursuit's summary, in any order. A word that is a number, as 2175 or #2175, also matches\n" +
			"the record with that number, and it lists first. Every status is searched,\n" +
			"because the record you remember may be the one that closed. Unclosed records\n" +
			"come next, then the highest placed score, then the newest.",
		Example: "  slate search rank renumber\n" +
			"  slate search 2175\n" +
			"  slate search \"device login\" --kind issue --json",
		Args:        cobra.MinimumNArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			if cmd.Flags().Changed("kind") && !slices.Contains(api.RecordKinds, kind) {
				return goclikit.UsageError(fmt.Errorf("unknown kind %q — one of: %s", kind, strings.Join(api.RecordKinds, ", ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			filter := api.RecordFilter{Search: strings.Join(args, " "), Kind: kind}
			records, err := client.ListRecords(cmd.Context(), filter, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), records)
			}
			printRecordsTable(cmd.OutOrStdout(), records)
			return nil
		},
	}
	cmd.Flags().StringVar(&kind, "kind", "", "Only records of this kind: "+strings.Join(api.RecordKinds, ", "))
	withFlagValues(cmd, "kind", api.RecordKinds...)
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output records as JSON to stdout")
	addLimitFlag(cmd, &limit)
	return cmd
}

func printRecordsTable(out io.Writer, records []api.RecordListed) {
	if len(records) == 0 {
		_, _ = fmt.Fprintln(out, "No record holds every word.")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "NUMBER\tKIND\tSTATUS\tSCORE\tTITLE")
	for _, record := range records {
		score := "—"
		if record.PlacedScore != nil {
			score = strconv.FormatFloat(*record.PlacedScore, 'f', 2, 64)
		}
		_, _ = fmt.Fprintf(tw, "#%d\t%s\t%s\t%s\t%s\n", record.Number, record.Kind, orDash(strValue(record.Status)), score, record.Title)
	}
	_ = tw.Flush()
}
