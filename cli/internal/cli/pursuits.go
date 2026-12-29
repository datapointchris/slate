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
	"github.com/spf13/pflag"

	"github.com/datapointchris/slate/cli/internal/api"
)

var pursuitHints = []string{
	anyRecordHint,
	"Pursuits that are not active are hidden: slate pursuits list --status all",
}

// The help each kind's --pursuit carries, on a create, an edit and a list.
const (
	pursuitSetHelp     = "Pursuit it serves, by number or exact name (repeatable; see: slate pursuits list)"
	pursuitReplaceHelp = "Pursuit, by number or exact name (repeatable; replaces the set, empty removes every pursuit)"
	pursuitFilterHelp  = "Only records in this pursuit, by number or exact name, an issue through its initiative (see: slate pursuits list)"
)

// pursuitCreateStatuses are where a new pursuit may start.
var pursuitCreateStatuses = []string{"active", "someday"}

// namesPursuitByName reports a --pursuit that pursuitNumbers reads from the API.
func namesPursuitByName(ref string) bool {
	return !isItemNumber(strings.TrimPrefix(ref, "#"))
}

// pursuitNumbers resolves each --pursuit to its number. A number passes as
// it is, so the API refuses one naming no pursuit. A name is read by the API,
// which names the near ones where it matches none.
func pursuitNumbers(cmd *cobra.Command, client *api.Client, refs []string) ([]int, error) {
	numbers := make([]int, 0, len(refs))
	for _, ref := range refs {
		if digits := strings.TrimPrefix(ref, "#"); isItemNumber(digits) {
			number, err := strconv.Atoi(digits)
			if err != nil {
				return nil, goclikit.UsageError(fmt.Errorf("--pursuit %q is not a number the API can read: %w", ref, err))
			}
			numbers = append(numbers, number)
			continue
		}
		pursuit, err := client.GetPursuit(cmd.Context(), ref, nil)
		if err != nil {
			return nil, handleArgumentAPIError(err)
		}
		numbers = append(numbers, pursuit.Number)
	}
	return numbers, nil
}

// pursuitsEdited reads an edit's --pursuit as its numbers: nil where it was
// not passed, an empty set where it was passed empty, and the numbers otherwise.
func pursuitsEdited(cmd *cobra.Command, client *api.Client, f *pflag.FlagSet, refs []string) (*[]int, error) {
	switch readFlagIntent(f, "pursuit") {
	case flagClears:
		return &[]int{}, nil
	case flagCarriesValues:
		numbers, err := pursuitNumbers(cmd, client, refs)
		if err != nil {
			return nil, err
		}
		return &numbers, nil
	case flagMixesEmptyWithValues:
		return nil, goclikit.UsageError(errors.New("--pursuit given both a value and an empty one — an empty value removes every pursuit, so pass one or the other"))
	case flagUntouched:
	}
	return nil, nil
}

// An API from before pursuits drops --pursuit from a request and answers
// as though it held it. Each check below refuses such an answer by the
// pursuits it carries.

// inPursuit says whether pursuits holds the one ref names, by number or
// by exact name.
func inPursuit(ref string, pursuits []api.PursuitSummary) bool {
	digits := strings.TrimPrefix(ref, "#")
	return slices.ContainsFunc(pursuits, func(pursuit api.PursuitSummary) bool {
		if isItemNumber(digits) {
			return strconv.Itoa(pursuit.Number) == digits
		}
		return pursuit.Name == ref
	})
}

// pursuitNamed is a --pursuit as an error names it: #N for a number, and
// the quoted name otherwise.
func pursuitNamed(ref string) string {
	if digits := strings.TrimPrefix(ref, "#"); isItemNumber(digits) {
		return "#" + digits
	}
	return strconv.Quote(ref)
}

// honoredPursuitWrite refuses a write whose answer is in other pursuits
// than the --pursuit it was sent. A nil want sent none.
func honoredPursuitWrite(want *[]int, number int, carried []api.PursuitSummary) error {
	if want == nil {
		return nil
	}
	got := make([]int, 0, len(carried))
	for _, pursuit := range carried {
		got = append(got, pursuit.Number)
	}
	wanted := slices.Clone(*want)
	slices.Sort(wanted)
	if slices.Equal(slices.Compact(wanted), got) {
		return nil
	}
	return fmt.Errorf("the API ignored --pursuit: #%d was written in %s rather than %s, so it predates pursuits",
		number, pursuitNumbersOrNone(got), pursuitNumbersOrNone(wanted))
}

// honoredIssuePursuitWrite skips an issue in an initiative, which answers with the initiative's pursuits.
func honoredIssuePursuitWrite(want *[]int, issue api.IssueDetail) error {
	if issue.Initiative != nil {
		return nil
	}
	return honoredPursuitWrite(want, issue.Number, issue.Pursuits)
}

// pursuitList is each pursuit by number and name, as a detail line reads it.
func pursuitList(pursuits []api.PursuitSummary) string {
	shown := make([]string, 0, len(pursuits))
	for _, pursuit := range pursuits {
		shown = append(shown, fmt.Sprintf("#%d %s", pursuit.Number, pursuit.Name))
	}
	return strings.Join(shown, ", ")
}

func pursuitNumbersOrNone(numbers []int) string {
	if len(numbers) == 0 {
		return "no pursuit"
	}
	shown := make([]string, 0, len(numbers))
	for _, number := range numbers {
		shown = append(shown, "#"+strconv.Itoa(number))
	}
	return strings.Join(shown, ", ")
}

func newPursuitsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "pursuits",
		Short: "Name the finite conditions the work brings about, and the work serving each",
		Long: "A pursuit is a finite condition that one stretch of work brings about, toward one\n" +
			"of the fleet vision's big ideas, read from what is measured rather than from time\n" +
			"spent. --serves names that idea by its key, and --measure names the command that\n" +
			"reads where the pursuit stands. It completes once the measure holds. Ideas,\n" +
			"initiatives and issues in no initiative join pursuits with --pursuit, and an issue\n" +
			"in an initiative reads its initiative's. `slate pursuits roadmap` orders a\n" +
			"pursuit's members in phases. A pursuit holds no work, so `slate next` never lists\n" +
			"one and no claim holds one. Effort spread thin moves none of them, so `slate\n" +
			"pursuits list` counts the active ones.",
		Example: "  slate pursuits list                                         the active ones, with what is in each\n" +
			"  slate pursuits create --name \"Data Warehouse\" --summary \"All data flows through the warehouse\" --serves fleet-data --measure \"warehouse-coverage --json\"\n" +
			"  slate initiatives edit 2653 --pursuit 2983\n" +
			"  slate issues list --pursuit 2983",
	})
	goclikit.WithRecoveryHints(cmd, pursuitHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading,
		newPursuitsListCommand(),
		newPursuitsShowCommand(),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		newPursuitsCreateCommand(),
		newPursuitsEditCommand(),
		newPursuitsCompleteCommand(),
		newPursuitsDropCommand(),
		newPursuitsShelveCommand(),
		newPursuitsReopenCommand(),
		newPursuitsRoadmapCommand(),
	)...)
	return cmd
}

func newPursuitsListCommand() *cobra.Command {
	var (
		asJSON        bool
		pursuitStatus string
		limit         int
	)
	cmd := &cobra.Command{
		Use:   "list",
		Short: "List the pursuits with the ideas and initiatives in each, active first",
		Long: "The header counts the active pursuits. INITIATIVES and IDEAS count every one\n" +
			"in the pursuit, whatever its status. SERVES is the key of the big idea it\n" +
			"serves, and MEASURE the command that reads where it stands, each - where none\n" +
			"is named yet.",
		Example:     "  slate pursuits list\n  slate pursuits list --status all --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if cmd.Flags().Changed("status") && !slices.Contains(api.PursuitStatuses, pursuitStatus) {
				return goclikit.UsageError(fmt.Errorf("unknown status %q — one of: %s", pursuitStatus, strings.Join(api.PursuitStatuses, ", ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.ListPursuits(ctx, pursuitStatus, limitFlag(cmd))
					return err
				})
			}
			pursuits, err := client.ListPursuits(cmd.Context(), pursuitStatus, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if !cmd.Flags().Changed("status") {
				defer noteHiddenByStatus(cmd, "Pursuits that are not active")
			}
			printPursuits(cmd.OutOrStdout(), pursuits)
			return nil
		},
	}
	cmd.Flags().StringVar(&pursuitStatus, "status", "", "One of: "+strings.Join(api.PursuitStatuses, ", ")+" (default active)")
	withFlagValues(cmd, "status", api.PursuitStatuses...)
	cmd.Flags().BoolVar(&asJSON, "json", false, resourceListJSONHelp)
	addFieldsFlag(cmd)
	addLimitFlag(cmd, &limit)
	return cmd
}

// pursuitShown is a pursuit, the initiatives list's row for each initiative in it,
// with its counts and checked steps, and the changes its show read. InitiativeRows is
// nil where its read failed, and InitiativeRowsError says why.
type pursuitShown struct {
	api.PursuitDetail
	InitiativeRows      []api.Initiative
	InitiativeRowsError string
	Changes             *recordChanges
}

// readPursuitShown reads the row of each initiative in the pursuit, whatever its
// status. The rows are one section of the show, so a failed read leaves the pursuit
// shown, each initiative by its number and name, and says why.
func readPursuitShown(cmd *cobra.Command, client *api.Client, pursuit api.PursuitDetail) pursuitShown {
	shown := pursuitShown{PursuitDetail: pursuit, InitiativeRows: []api.Initiative{}}
	if len(pursuit.Initiatives) == 0 {
		return shown
	}
	filter := api.InitiativeFilter{Status: "all", Pursuit: strconv.Itoa(pursuit.Number)}
	initiatives, err := client.ListInitiatives(cmd.Context(), filter, nil)
	if err != nil {
		shown.InitiativeRows = nil
		shown.InitiativeRowsError = fmt.Sprintf("each initiative's counts and steps were not read: %v", handleAPIError(err))
		return shown
	}
	shown.InitiativeRows = initiatives
	return shown
}

// noteInitiativeRows says on stderr why a show prints no counts or steps.
func noteInitiativeRows(cmd *cobra.Command, shown pursuitShown) {
	if shown.InitiativeRowsError != "" {
		_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "Warning: %s\n", shown.InitiativeRowsError)
	}
}

func newPursuitsShowCommand() *cobra.Command {
	var (
		asJSON      bool
		changeCount int
	)
	cmd := &cobra.Command{
		Use:   "show <pursuit>",
		Short: "Show a pursuit, its roadmap, each idea, initiative and free issue in it, and its changes",
		Long: "A pursuit is named by its number or its exact name. The big idea it serves and\n" +
			"its measure print, or none where neither is named yet. Its roadmap prints with its\n" +
			"version, each phase in order with each record in it. Each initiative in it,\n" +
			"whatever its status, prints with its open, done and canceled issues and the steps\n" +
			"checked on it. Each idea and free issue prints by number and title.",
		Example:     "  slate pursuits show 2983\n  slate pursuits show 2983 --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.GetPursuit(ctx, args[0], changesAsked(cmd, changeCount))
					return err
				})
			}
			pursuit, err := client.GetPursuit(cmd.Context(), args[0], nil)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			shown := readPursuitShown(cmd, client, pursuit)
			defer noteInitiativeRows(cmd, shown)
			if shown.Changes, err = readChanges(cmd, client, pursuit.Number, changeCount); err != nil {
				return err
			}
			defer noteChanges(cmd, shown.Changes)
			printPursuitShown(cmd.OutOrStdout(), shown, nil, time.Now())
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the pursuit as its resource, its initiatives under status.initiatives, as JSON to stdout")
	addFieldsFlag(cmd)
	addChangesFlag(cmd, &changeCount)
	return cmd
}

func newPursuitsCreateCommand() *cobra.Command {
	var (
		name, summary, description, measure, serves, pursuitStatus string
		asJSON                                                     bool
	)
	cmd := &cobra.Command{
		Use:   "create --name <name> --summary <what it means> [flags]",
		Short: "Name a finite condition the work brings about, toward one of the vision's big ideas",
		Long: "--summary says what the condition means, on one line, and is required.\n" +
			"--serves names the big idea it serves by its key in the fleet vision's table.\n" +
			"--measure names the command that reads where it stands, on one line. An\n" +
			"active pursuit's name is its own, so a second active one by that name is\n" +
			"refused. --status someday names it without taking it up, and `slate pursuits\n" +
			"reopen` takes it up later.",
		Example:     "  slate pursuits create --name \"Data Warehouse\" --summary \"All data flows through the warehouse, and every tool queries its tables\"",
		Args:        cobra.NoArgs,
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if strings.TrimSpace(name) == "" {
				return goclikit.UsageError(errors.New("--name is required"))
			}
			if strings.TrimSpace(summary) == "" {
				return goclikit.UsageError(errors.New("--summary is required — say what the condition means, on one line"))
			}
			f := cmd.Flags()
			if f.Changed("status") && !slices.Contains(pursuitCreateStatuses, pursuitStatus) {
				return goclikit.UsageError(fmt.Errorf("unknown status %q — one of: %s", pursuitStatus, strings.Join(pursuitCreateStatuses, ", ")))
			}
			in := api.PursuitCreateInput{
				Name: name, Summary: summary, Description: valuedStrFlag(f, "description", &description),
				Measure: valuedStrFlag(f, "measure", &measure), Serves: valuedStrFlag(f, "serves", &serves), Status: nonEmpty(pursuitStatus),
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.CreatePursuit(ctx, in)
					return err
				})
			}
			written, err := client.CreatePursuit(cmd.Context(), in)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), pursuitLine("Named", written.Pursuit))
		},
	}
	cmd.Flags().StringVar(&name, "name", "", "Pursuit name, unique among active ones (required)")
	cmd.Flags().StringVar(&summary, "summary", "", "What the condition means, on one line (required)")
	cmd.Flags().StringVar(&description, "description", "", "The pursuit in full")
	cmd.Flags().StringVar(&measure, "measure", "", "The command that reads where it stands, on one line")
	cmd.Flags().StringVar(&serves, "serves", "", "The key of the big idea it serves, from the fleet vision's table, as fleet-data")
	cmd.Flags().StringVar(&pursuitStatus, "status", "", "One of: "+strings.Join(pursuitCreateStatuses, ", ")+" (default active)")
	withFlagValues(cmd, "status", pursuitCreateStatuses...)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newPursuitsEditCommand() *cobra.Command {
	var (
		name, summary, description, measure, serves string
		asJSON                                      bool
	)
	cmd := &cobra.Command{
		Use:   "edit <pursuit> [flags]",
		Short: "Rename a pursuit, or change its summary, description, measure or the big idea it serves",
		Long: "Update only the fields whose flags you pass. --description \"\", --measure \"\"\n" +
			"and --serves \"\" each clear their field. Status moves through complete, drop,\n" +
			"shelve and reopen, and the roadmap through `slate pursuits roadmap set`.",
		Example: "  slate pursuits edit 2983 --name \"Warehouse\"\n" +
			"  slate pursuits edit 2950 --summary \"Every tool reads the warehouse\"\n" +
			"  slate pursuits edit 2950 --measure \"warehouse-coverage --json\"\n" +
			"  slate pursuits edit 2950 --serves fleet-data",
		SuggestFor:  editMistakenFor,
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			f := cmd.Flags()
			in := api.PursuitUpdateInput{
				Name:        valuedStrFlag(f, "name", &name),
				Summary:     valuedStrFlag(f, "summary", &summary),
				Description: valuedStrFlag(f, "description", &description),
				Measure:     valuedStrFlag(f, "measure", &measure),
				Serves:      valuedStrFlag(f, "serves", &serves),
			}
			var clear []string
			for _, field := range []string{"description", "measure", "serves"} {
				if readFlagIntent(f, field) == flagClears {
					clear = append(clear, field)
				}
			}
			if in == (api.PursuitUpdateInput{}) && len(clear) == 0 {
				return goclikit.UsageError(errors.New("nothing to change — pass at least one of --name/--summary/--description/--measure/--serves"))
			}
			return runPursuitUpdate(cmd, args[0], in, clear, asJSON, "Updated")
		},
	}
	cmd.Flags().StringVar(&name, "name", "", "New name")
	cmd.Flags().StringVar(&summary, "summary", "", "What the condition means, on one line")
	cmd.Flags().StringVar(&description, "description", "", "New description (empty clears)")
	cmd.Flags().StringVar(&measure, "measure", "", "The command that reads where it stands, on one line (empty clears)")
	cmd.Flags().StringVar(&serves, "serves", "", "The key of the big idea it serves, from the fleet vision's table (empty clears)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newPursuitsShelveCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "shelve <pursuit>",
		Short: "Set a pursuit aside for someday, out of the active count",
		Long: "For a condition that is named but not taken up. Every idea and initiative in\n" +
			"it stays in it, and it gives up its name, so a new pursuit may take it.\n" +
			"`slate pursuits reopen` takes it up again.",
		Example:     "  slate pursuits shelve \"Mobile App\"",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			someday := "someday"
			return runPursuitUpdate(cmd, args[0], api.PursuitUpdateInput{Status: &someday}, nil, asJSON, "Shelved")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newPursuitsReopenCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "reopen <pursuit>",
		Short:       "Return a shelved or finished pursuit to the active list",
		Long:        "Refused if an active pursuit has taken the name in the meantime.",
		Example:     "  slate pursuits reopen \"Mobile App\"",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			active := "active"
			return runPursuitUpdate(cmd, args[0], api.PursuitUpdateInput{Status: &active}, nil, asJSON, "Reopened")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newPursuitsCompleteCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "complete <pursuit>",
		Short:       "Mark a pursuit held, which hides it",
		Long:        "Every idea and initiative in it stays in it, and keeps its own status.",
		Example:     "  slate pursuits complete 2983",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			completed := "completed"
			return runPursuitUpdate(cmd, args[0], api.PursuitUpdateInput{Status: &completed}, nil, asJSON, "Completed")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newPursuitsDropCommand() *cobra.Command {
	var (
		reason string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:         "drop <pursuit> --reason <why>",
		Short:       "Close a pursuit the work will no longer serve",
		Long:        "--reason is required, so nobody takes it up again without reading why.",
		Example:     "  slate pursuits drop \"Mobile App\" --reason \"Folded into Web Client\"",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			if strings.TrimSpace(reason) == "" {
				return goclikit.UsageError(errors.New("--reason is required — say why it is dropped"))
			}
			dropped := "dropped"
			return runPursuitUpdate(cmd, args[0], api.PursuitUpdateInput{Status: &dropped, StatusReason: &reason}, nil, asJSON, "Dropped")
		},
	}
	cmd.Flags().StringVar(&reason, "reason", "", "Why it is dropped (required)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func runPursuitUpdate(cmd *cobra.Command, ref string, in api.PursuitUpdateInput, clear []string, asJSON bool, verb string) error {
	client, err := newAPIClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	if asJSON {
		return printWrittenResource(cmd, func(ctx context.Context) error {
			_, err := client.UpdatePursuit(ctx, ref, in, clear)
			return err
		})
	}
	written, err := client.UpdatePursuit(cmd.Context(), ref, in, clear)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), pursuitLine(verb, written.Pursuit))
}

func pursuitLine(verb string, pursuit api.Pursuit) string {
	return fmt.Sprintf("%s pursuit #%d %q (%s)", verb, pursuit.Number, pursuit.Name, pursuit.Status)
}

func printPursuits(out io.Writer, pursuits []api.Pursuit) {
	active := 0
	for _, pursuit := range pursuits {
		if pursuit.Status == "active" {
			active++
		}
	}
	_, _ = fmt.Fprintf(out, "%d active %s\n\n", active, plural(active, "pursuit", "pursuits"))
	if len(pursuits) == 0 {
		_, _ = fmt.Fprintln(out, "No pursuits. Name one with `slate pursuits create --name ... --summary ...`.")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "NUMBER\tSTATUS\tINITIATIVES\tIDEAS\tSERVES\tNAME\tSUMMARY\tMEASURE")
	for _, pursuit := range pursuits {
		_, _ = fmt.Fprintf(tw, "#%d\t%s\t%d\t%d\t%s\t%s\t%s\t%s\n",
			pursuit.Number, pursuit.Status, len(pursuit.Initiatives), len(pursuit.Ideas), valueOrDash(pursuit.Serves), pursuit.Name, pursuit.Summary,
			valueOrDash(pursuit.Measure))
	}
	_ = tw.Flush()
}

// printPursuitShown is what every show of a pursuit prints.
func printPursuitShown(out io.Writer, shown pursuitShown, conditions []api.Condition, now time.Time) {
	printPursuitDetail(out, api.Project[api.Pursuit](shown.PursuitDetail), shown.InitiativeRows, shown.Documents, conditions)
	printRecordParts(out, api.Project[api.RecordParts](shown), now)
	printChanges(out, shown.Changes, now)
}

func printPursuitDetail(out io.Writer, pursuit api.Pursuit, counted []api.Initiative, documents []api.DocumentSummary, conditions []api.Condition) {
	p := gotermstyle.PaletteFor(out)
	_, _ = fmt.Fprintf(out, "%s  %s\n", p.Cyan("#"+strconv.Itoa(pursuit.Number)), p.Bold(pursuit.Name))
	_, _ = fmt.Fprintf(out, "  summary:      %s\n", pursuit.Summary)
	serves := strValue(pursuit.Serves)
	if serves == "" {
		serves = "none — `slate pursuits edit " + strconv.Itoa(pursuit.Number) + " --serves <key>` names the big idea it serves"
	}
	_, _ = fmt.Fprintf(out, "  serves:       %s\n", serves)
	measure := strValue(pursuit.Measure)
	if measure == "" {
		measure = "none — `slate pursuits edit " + strconv.Itoa(pursuit.Number) + " --measure <command>` names one"
	}
	_, _ = fmt.Fprintf(out, "  measure:      %s\n", measure)
	status := pursuit.Status
	if pursuit.ClosedTS != nil {
		status += " (" + localDay(*pursuit.ClosedTS) + ")"
	}
	_, _ = fmt.Fprintf(out, "  status:       %s\n", status)
	if reason := strValue(pursuit.StatusReason); reason != "" {
		_, _ = fmt.Fprintf(out, "  reason:       %s\n", reason)
	}
	if len(conditions) > 0 {
		_, _ = fmt.Fprintf(out, "  conditions:   %s\n", conditionsLine(p, conditions))
	}
	printRoadmap(out, pursuit)
	printMembers(out, "initiatives:", pursuit.Initiatives, initiativeCountsLines(p, counted))
	printMembers(out, "ideas:", pursuit.Ideas, nil)
	printMembers(out, "issues:", pursuit.Issues, nil)
	_, _ = fmt.Fprintf(out, "  %-13s %s\n", "documents:", documentsField(documents))
	if description := strValue(pursuit.Description); description != "" {
		_, _ = fmt.Fprintf(out, "\nDescription:\n%s\n", indent(description, "  "))
	}
}

// printMembers prints each record in a pursuit a line under the label, with
// its status where it has one, or none under the label where it holds none.
// Where lines holds a record's number, its line prints in their place.
func printMembers(out io.Writer, label string, members []api.RecordSummary, lines map[int]string) {
	if len(members) == 0 {
		_, _ = fmt.Fprintf(out, "  %-13s none\n", label)
		return
	}
	for i, member := range members {
		if i == 0 {
			_, _ = fmt.Fprintf(out, "  %-13s ", label)
		} else {
			_, _ = fmt.Fprintf(out, "  %-13s ", "")
		}
		line, held := lines[member.Number]
		if !held {
			line = fmt.Sprintf("#%d %s", member.Number, member.Title)
			if status := strValue(member.Status); status != "" {
				line += " (" + status + ")"
			}
		}
		_, _ = fmt.Fprintln(out, line)
	}
}

// initiativeCountsLines is each initiative's line by its number: its name and
// status, its open, done and canceled issues, and each step checked on it.
func initiativeCountsLines(p gotermstyle.Palette, initiatives []api.Initiative) map[int]string {
	lines := make(map[int]string, len(initiatives))
	for _, initiative := range initiatives {
		line := fmt.Sprintf("#%d %s (%s) · %d open, %d done, %d canceled",
			initiative.Number, initiative.Name, initiative.Status, initiative.OpenCount, initiative.CompletedCount, initiative.CanceledCount)
		if checked := paintedCheckedSteps(p, initiative.Steps); checked != "" {
			line += " · " + checked
		}
		lines[initiative.Number] = line
	}
	return lines
}

// valueOrDash is a column's value, and - where it is null or empty.
func valueOrDash(value *string) string {
	if shown := strValue(value); shown != "" {
		return shown
	}
	return "-"
}
