package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"slices"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// The ways to find a record after a 404, whatever its kind.
const (
	anyRecordHint = "Any record by its number, whatever its kind: slate show <number>"
	searchHint    = "Search every kind by number, title or description: slate search <words>"
)

func newShowCommand() *cobra.Command {
	var (
		asJSON      bool
		changeCount int
		follow      bool
		since       string
		limit       int
	)
	cmd := &cobra.Command{
		Use:        "show <number, name or collection>...",
		SuggestFor: []string{"get", "view", "record", "records"},
		Short:      "Show the idea, initiative, issue, pursuit, worklog or collection a number or name names",
		Long: "Ideas, initiatives, issues and pursuits share one number sequence, so a\n" +
			"number names one record whatever its kind. A worklog is named under its\n" +
			"record's number, so 412.2 is the second worklog on #412. A full name reads the\n" +
			"same: slate/records/412 and slate/worklogs/412.2. slate/records and\n" +
			"slate/worklogs name each collection whole, and print its list.\n\n" +
			"A record prints what its kind's own show prints: `slate show 412` and\n" +
			"`slate issues show 412` read the same. Several numbers or names print each in\n" +
			"turn, whatever their kinds, so `slate show 1501 412` reads an initiative and an\n" +
			"issue in one call. Each is checked before any is read, and the records among\n" +
			"them are read together, up to 100 to a request. A number that holds no record\n" +
			"prints `error: record <n> not found` to stderr in its place, as one whose\n" +
			"record failed to read prints its error, and the rest still print. The command\n" +
			"then exits 1. With --json each prints as its own resource.\n" +
			"An issue, initiative or idea shows its\n" +
			"score, each factor with its weight, its payback band, and its cost estimate.\n" +
			"Every record's header names its documents and their latest versions, or none,\n" +
			"so `slate documents show 412 <name>` reads one with no list first.\n" +
			"--changes ends a record's show with its latest changes, newest first: each\n" +
			"write to the record and to the rows hanging off it. --json prints the\n" +
			"resource, which carries the score, the estimate, an initiative's issues and a\n" +
			"pursuit's initiatives, and its changes only when --changes is set.\n\n" +
			"--fields reads only the parts it names, and the API composes only those:\n" +
			"paths such as spec.title, field groups such as ScoreStanding, or the sets\n" +
			"header and header-and-description. Text prints the #<n> <title> line, a line\n" +
			"for each short field and a section for each long one, or one path's bare\n" +
			"value, headed #<n> where several records answer. A field with no value prints\n" +
			"(none). --json prints the cut resource.\n\n" +
			"--follow and --since take one number or name.\n" +
			"--follow prints the read, then one line per change to what it names, as the\n" +
			"change feed serves it, until interrupted. With --json the read and each\n" +
			"change print as one JSON line each, a change as its CloudEvent. Each event's\n" +
			"feedcursor is where the feed stood after it. --since <cursor> prints the\n" +
			"changes after that cursor and exits once none is newer; with --follow it\n" +
			"goes on. A restore of slate's database ends every cursor, so a follow reads\n" +
			"its subject again, prints one line saying so, and goes on. A feed that stops\n" +
			"answering exits 4. An interrupt prints the cursor to resume at, then exits 130.",
		Example: "  slate show 412\n  slate show '#1501' --json\n  slate show 1501 412\n  slate show 412.2\n" +
			"  slate show 1501 --fields header\n  slate show 412 --fields spec.description\n" +
			"  slate show slate/records/412 --follow\n  slate show slate/records --follow --json\n" +
			"  slate show slate/worklogs --since 3.81234.5501",
		Args:        cobra.MinimumNArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			targets := make([]shown, len(args))
			for i, arg := range args {
				target, err := parseShown(arg)
				if err != nil {
					return err
				}
				if err := checkFollowFlags(cmd, target, since); err != nil {
					return err
				}
				targets[i] = target
			}
			if len(targets) > 1 && (follow || since != "") {
				return goclikit.UsageError(errors.New("--follow and --since watch one number or name; pass one, or drop the flag to read each in turn"))
			}
			if selectsFields(cmd) && (follow || since != "") {
				return goclikit.UsageError(errors.New("--fields cuts one read, and --follow and --since print changes; drop one of them"))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if len(targets) > 1 {
				return showSeveral(cmd, client, targets, asJSON, changeCount)
			}
			target := targets[0]
			watch := &feedWatch{cmd: cmd, client: client, target: target, asJSON: asJSON}
			switch {
			case since != "":
				if !target.isCollection() {
					if _, _, _, err := watch.readShown(cmd.Context(), nil); err != nil {
						return handleArgumentAPIError(err)
					}
				}
				return watch.follow(since, follow, limitFlag(cmd))
			case follow && asJSON:
				cursor, err := watch.printRead(limitFlag(cmd))
				if err != nil {
					return handleArgumentAPIError(err)
				}
				return watch.follow(cursor, true, limitFlag(cmd))
			case follow:
				cursor, err := watch.startCursor(func() (string, error) { return showOnce(cmd, client, target, false, changeCount) })
				if err != nil {
					return err
				}
				return watch.follow(cursor, true, limitFlag(cmd))
			default:
				_, err := showOnce(cmd, client, target, asJSON, changeCount)
				return err
			}
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the record, worklog or list as its resource, as JSON to stdout; with --follow or --since, one JSON line each")
	addChangesFlag(cmd, &changeCount)
	cmd.Flags().BoolVarP(&follow, "follow", "f", false, "After the read, print each change to what it names as the change feed serves it, until interrupted")
	cmd.Flags().StringVar(&since, "since", "", "Print the changes after this feed cursor, then exit, or with --follow go on; prints no read first")
	addLimitFlag(cmd, &limit)
	addFieldsFlag(cmd)
	return goclikit.WithRecoveryHints(cmd, searchHint, worklogHints[0])
}

// showOnce prints what is shown once: a record or a worklog as its kind's show prints it, or a
// collection as its list. It answers the name of what it printed, which a retired number leaves
// for the record it leads to.
func showOnce(cmd *cobra.Command, client *api.Client, target shown, asJSON bool, changeCount int) (string, error) {
	out, now := cmd.OutOrStdout(), time.Now()
	switch {
	case target.isCollection() && target.isWorklog():
		if asJSON || selectsFields(cmd) {
			return target.name, printResource(cmd, func(ctx context.Context) error {
				_, err := client.ListWorklogs(ctx, api.WorklogFilter{}, limitFlag(cmd))
				return err
			})
		}
		worklogs, err := client.ListWorklogs(cmd.Context(), api.WorklogFilter{}, limitFlag(cmd))
		if err != nil {
			return "", handleArgumentAPIError(err)
		}
		printWorklogsTable(out, worklogs, now)
		return target.name, nil
	case target.isCollection():
		if asJSON || selectsFields(cmd) {
			return target.name, printResource(cmd, func(ctx context.Context) error {
				_, err := client.ListRecords(ctx, api.RecordFilter{}, limitFlag(cmd))
				return err
			})
		}
		records, err := client.ListRecords(cmd.Context(), api.RecordFilter{}, limitFlag(cmd))
		if err != nil {
			return "", handleArgumentAPIError(err)
		}
		if len(records) == 0 {
			_, _ = fmt.Fprintln(out, "No records.")
			return target.name, nil
		}
		printRecordsTable(out, records)
		return target.name, nil
	case target.isWorklog():
		return showWorklog(cmd, client, target.ref, asJSON)
	}
	if asJSON || selectsFields(cmd) {
		return target.name, printResource(cmd, func(ctx context.Context) error {
			_, err := client.GetRecord(ctx, target.ref, issueZone(), changesAsked(cmd, changeCount))
			return err
		})
	}
	record, err := client.GetRecord(cmd.Context(), target.ref, issueZone(), nil)
	if err != nil {
		return "", handleArgumentAPIError(err)
	}
	return printRecordShown(cmd, client, target.ref, record, func() []api.Condition { return readConditions(cmd, client, record.Number) }, changeCount)
}

// printRecordShown prints a record read as asked as its kind's show prints it, with the
// conditions that conditions reads, and answers its name.
func printRecordShown(cmd *cobra.Command, client *api.Client, asked string, record api.Record, conditions func() []api.Condition, changeCount int) (string, error) {
	out, now := cmd.OutOrStdout(), time.Now()
	name := recordResourceName(record.Number)
	if line := leadsToLine(asked, record); line != "" {
		_, _ = fmt.Fprintln(out, line)
	}
	changes, err := readChanges(cmd, client, record.Number, changeCount)
	if err != nil {
		return "", err
	}
	defer noteChanges(cmd, changes)
	scoring := recordScoring{Score: record.Score, Estimate: record.Estimate}
	switch record.Kind {
	case api.RecordKindIdea:
		printIdeaDetail(out, *record.Idea, conditions(), now)
		printScoring(out, scoring)
		printChanges(out, changes, now)
	case api.RecordKindInitiative:
		initiative, err := readInitiativeIssues(cmd, client, *record.Initiative)
		if err != nil {
			return "", err
		}
		initiative.Changes = changes
		initiative.recordScoring = scoring
		printInitiativeShown(cmd, initiative, conditions())
	case api.RecordKindIssue:
		printIssueDetail(out, *record.Issue, conditions(), now)
		printScoring(out, scoring)
		printChanges(out, changes, now)
	case api.RecordKindPursuit:
		pursuit := readPursuitShown(cmd, client, *record.Pursuit)
		defer noteInitiativeRows(cmd, pursuit)
		pursuit.Changes = changes
		printPursuitShown(out, pursuit, conditions(), now)
	default:
		return "", fmt.Errorf("#%d is of kind %q, which slate show cannot print", record.Number, record.Kind)
	}
	return name, nil
}

func showWorklog(cmd *cobra.Command, client *api.Client, name string, asJSON bool) (string, error) {
	if asJSON || selectsFields(cmd) {
		return worklogResourceName(name), printResource(cmd, func(ctx context.Context) error {
			_, err := client.GetWorklog(ctx, name)
			return err
		})
	}
	worklog, err := client.GetWorklog(cmd.Context(), name)
	if err != nil {
		return "", handleArgumentAPIError(err)
	}
	out := cmd.OutOrStdout()
	if worklog.Name != name {
		_, _ = fmt.Fprintf(out, "Worklog %s is now %s.\n", name, worklog.Name)
	}
	printWorklogDetail(out, worklog, readWorklogConditions(cmd, client, worklog.Name), time.Now())
	return worklogResourceName(worklog.Name), nil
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
		Long: "Every word must appear in the title, the description, an issue's acceptance, or\n" +
			"an initiative's or a pursuit's summary, in any order. A double-quoted run inside\n" +
			"the words matches only as one phrase. The shell strips outer quotes, so a phrase\n" +
			"is typed inside single ones, as '\"device login\"'. A word that is a number, as\n" +
			"2175 or #2175, also matches the record with that number, and it lists first.\n" +
			"Every status is searched, because the record you remember may be the one that\n" +
			"closed. Unclosed records come next, then the highest placed score, then the\n" +
			"newest.\n\n" +
			"Search narrows by kind alone. Issues on one repo are found with\n" +
			"slate issues list --repo <repo> --search <words>.",
		Example: "  slate search rank renumber\n" +
			"  slate search 2175\n" +
			"  slate search \"device login\" --kind issue --json\n" +
			"  slate search '\"device login\"' --kind issue",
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
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.ListRecords(ctx, filter, limitFlag(cmd))
					return err
				})
			}
			records, err := client.ListRecords(cmd.Context(), filter, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			printRecordsTable(cmd.OutOrStdout(), records)
			return nil
		},
	}
	cmd.Flags().StringVar(&kind, "kind", "", "Only records of this kind: "+strings.Join(api.RecordKinds, ", "))
	withFlagValues(cmd, "kind", api.RecordKinds...)
	cmd.Flags().BoolVar(&asJSON, "json", false, resourceListJSONHelp)
	addLimitFlag(cmd, &limit)
	addFieldsFlag(cmd)
	return cmd
}

// printRecordsTable prints one row per record a search found. On a terminal
// the TITLE is cut at the terminal's edge. The columns before TITLE are
// measured first, because tabwriter sizes them only as it flushes.
func printRecordsTable(out io.Writer, records []api.RecordListed) {
	if len(records) == 0 {
		_, _ = fmt.Fprintln(out, "No record holds every word.")
		return
	}
	header := []string{"NUMBER", "KIND", "STATUS", "SCORE"}
	rows := make([][]string, len(records))
	for i, record := range records {
		score := "—"
		if record.PlacedScore != nil {
			score = strconv.FormatFloat(*record.PlacedScore, 'f', 2, 64)
		}
		rows[i] = []string{fmt.Sprintf("#%d", record.Number), record.Kind, orDash(strValue(record.Status)), score}
	}
	fit := func(text string) string { return text }
	if clipsToTerminal(out) {
		widths := make([]int, len(header))
		for c := range header {
			column := []string{header[c]}
			for _, row := range rows {
				column = append(column, row[c])
			}
			widths[c] = widest(column)
		}
		start := lastColumnStart(widths)
		fit = func(text string) string { return gotermstyle.Clip(text, start) }
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, strings.Join(append(header, "TITLE"), "\t"))
	for i, record := range records {
		_, _ = fmt.Fprintln(tw, strings.Join(append(rows[i], fit(record.Title)), "\t"))
	}
	_ = tw.Flush()
}
