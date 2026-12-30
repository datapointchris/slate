package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gotermboard"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

var initiativeHints = []string{
	anyRecordHint,
	"Someday, completed and dropped initiatives are hidden: slate initiatives list --status all",
}

func newInitiativesCommand() *cobra.Command {
	list := newInitiativesListCommand()
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "initiatives",
		Short: "Group the issues that ship one outcome",
		RunE:  runsBare(list),
		Long: "Bare slate initiatives lists them, as slate initiatives list does.\n" +
			"\n" +
			"An initiative is an outcome that finishes. Most issues belong to none. An\n" +
			"active initiative's issues share its slot in the queue. A finished\n" +
			"initiative takes no new issues and leaves the ones it holds as they are. A\n" +
			"someday initiative is held back until it is reopened, and so are its issues,\n" +
			"except one that work outside someday depends on. An initiative starts with\n" +
			"autofix off, so an unattended fix never lands one of its steps alone.\n" +
			"An initiative shares its number sequence with ideas and issues,\n" +
			"and promoting an idea turns it into one under the same number.",
		Example: "  slate initiatives list                         the active ones, in the order to work them\n" +
			"  slate initiatives progress \"Ship the tracker\"  its bar, what runs, waits and comes next\n" +
			"  slate initiatives show 1501                    its claims, unclosed issues and changes\n" +
			"  slate initiatives complete \"Ship the tracker\"  close it once the outcome ships",
	})
	goclikit.WithRecoveryHints(cmd, initiativeHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading,
		list,
		newInitiativesShowCommand(),
		newInitiativesProgressCommand(),
		newInitiativesBoardCommand(),
		newInitiativesStepsCommand(),
		newInitiativesScenariosCommand(),
		newInitiativesSharedPathsCommand(),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		newInitiativesCreateCommand(),
		newInitiativesEditCommand(),
		newRefsLinkCommand("initiative",
			"  slate initiatives link 1800 capture/01a1b689-a5d6-7852-b675-6acbd13ece24\n"+
				"  slate initiatives link \"Ship the tracker\" https://example.com/thread/9 --note \"Where it came up\""),
		newInitiativesCompleteCommand(),
		newInitiativesDropCommand(),
		newInitiativesShelveCommand(),
		newInitiativesReopenCommand(),
		newInitiativesFoldCommand(),
		newInitiativesPinCommand(),
		newInitiativesUnpinCommand(),
		newInitiativesStepOutcomeCommand(),
		newInitiativesDeleteCommand(),
	)...)
	return cmd
}

func newInitiativesListCommand() *cobra.Command {
	var (
		asJSON           bool
		initiativeStatus string
		sort             string
		tag              string
		pursuit          string
		ref              string
		limit            int
	)
	cmd := &cobra.Command{
		Use:   "list",
		Short: "List the active initiatives in the order to work them",
		Long: "Active initiatives in work order: the pinned first, then by the score an\n" +
			"upkeep pass placed, highest first, and the unscored oldest first. Each row\n" +
			"names the band of its effective score: " + strings.Join(api.Bands, ", ") + ".\n" +
			"Someday, completed and dropped ones are hidden until --status asks for them,\n" +
			"and come after the active ones, finished ones latest first.\n\n" +
			"Each row leads with the initiative's number, which every initiative command\n" +
			"and --initiative flag accepts. The bar is its issues done over done and open.\n" +
			"Once a step of its life is checked, a second line marks each step, a checked\n" +
			"one with the day its worklog ended.\n\n" +
			"`slate tui` opens the same initiatives as a board that keeps itself current.",
		Example: "  slate initiatives list\n  slate initiatives list --sort open --tag security\n" +
			"  slate initiatives list --status all --ref capture/\n  slate initiatives list --status all --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if cmd.Flags().Changed("status") && !slices.Contains(api.InitiativeStatuses, initiativeStatus) {
				return goclikit.UsageError(fmt.Errorf("unknown status %q — one of: %s", initiativeStatus, strings.Join(api.InitiativeStatuses, ", ")))
			}
			if cmd.Flags().Changed("sort") && !slices.Contains(api.InitiativeSorts, sort) {
				return goclikit.UsageError(fmt.Errorf("unknown sort %q — one of: %s", sort, strings.Join(api.InitiativeSorts, ", ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			filter := api.InitiativeFilter{Status: initiativeStatus, Sort: sort, Tag: tag, Pursuit: pursuit, Ref: ref}
			if !cmd.Flags().Changed("status") {
				defer noteHiddenByStatus(cmd, "Someday, completed and dropped initiatives")
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.ListInitiatives(ctx, filter, limitFlag(cmd))
					return err
				})
			}
			initiatives, err := client.ListInitiatives(cmd.Context(), filter, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if err := honoredGroupings(groupingFilter{tag, pursuit, ref}, initiatives, initiativeGrouped); err != nil {
				return err
			}
			printInitiativesTable(cmd.OutOrStdout(), initiatives, sort)
			return nil
		},
	}
	cmd.Flags().StringVar(&initiativeStatus, "status", "", "One of: "+strings.Join(api.InitiativeStatuses, ", ")+" (default active)")
	withFlagValues(cmd, "status", api.InitiativeStatuses...)
	cmd.Flags().StringVar(&sort, "sort", "", "One of: "+strings.Join(api.InitiativeSorts, ", ")+" (default score); open puts the most unclosed issues first")
	withFlagValues(cmd, "sort", api.InitiativeSorts...)
	cmd.Flags().StringVar(&tag, "tag", "", "Only initiatives carrying this tag (see: slate tags list)")
	cmd.Flags().StringVar(&pursuit, "pursuit", "", "Only initiatives in this pursuit, by number or exact name (see: slate pursuits list)")
	cmd.Flags().StringVar(&ref, "ref", "", refFilterHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, resourceListJSONHelp)
	addFieldsFlag(cmd)
	addLimitFlag(cmd, &limit)
	return cmd
}

func newInitiativesShowCommand() *cobra.Command {
	var (
		asJSON      bool
		changeCount int
	)
	cmd := &cobra.Command{
		Use:         "show <initiative>",
		Short:       "Show an initiative, its claims, its unclosed issues in queue order, and its changes",
		Example:     "  slate initiatives show 1501\n  slate initiatives show \"Ship the tracker\"",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.GetInitiative(ctx, args[0], changesAsked(cmd, changeCount))
					return err
				})
			}
			initiative, err := client.GetInitiative(cmd.Context(), args[0], nil)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			shown, err := readInitiativeIssues(cmd, client, initiative)
			if err != nil {
				return err
			}
			if shown.Changes, err = readChanges(cmd, client, initiative.Number, changeCount); err != nil {
				return err
			}
			defer noteChanges(cmd, shown.Changes)
			shown.recordScoring = readScoring(cmd, client, initiative.Number)
			printInitiativeShown(cmd, shown, nil)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the initiative as its resource, its unclosed issues under status.issues, as JSON to stdout")
	addFieldsFlag(cmd)
	addChangesFlag(cmd, &changeCount)
	return cmd
}

// initiativeShown is an initiative beside its unclosed issues, and the changes
// the show read, as every show of one prints it.
type initiativeShown struct {
	api.InitiativeDetail
	recordScoring
	Issues  []api.Issue
	Changes *recordChanges
}

// readInitiativeIssues reads the unclosed issues an initiative's show lists.
func readInitiativeIssues(cmd *cobra.Command, client *api.Client, initiative api.InitiativeDetail) (initiativeShown, error) {
	// The filter is the initiative's id from the read before, never the
	// caller's argument, so a refusal here is not theirs to fix.
	issues, err := client.ListIssues(cmd.Context(), api.IssueFilter{Initiative: initiative.ID}, api.Window{}, issueZone(), nil)
	if err != nil {
		return initiativeShown{}, handleAPIError(err)
	}
	return initiativeShown{InitiativeDetail: initiative, Issues: issues}, nil
}

func printInitiativeShown(cmd *cobra.Command, shown initiativeShown, conditions []api.Condition) {
	out, now := cmd.OutOrStdout(), time.Now()
	printInitiativeDetail(out, api.Project[api.Initiative](shown.InitiativeDetail), shown.Documents, conditions)
	printRecordParts(out, api.Project[api.RecordParts](shown), now)
	_, _ = fmt.Fprintf(out, "\nUnclosed issues (%d):\n", len(shown.Issues))
	if len(shown.Issues) == 0 {
		_, _ = fmt.Fprintln(out, "  (none)")
	} else {
		printIssuesTable(out, shown.Issues, now)
		noteInheritedScore(cmd.ErrOrStderr(), slices.ContainsFunc(shown.Issues, isScoreInherited))
	}
	printScoring(out, shown.recordScoring)
	printChanges(out, shown.Changes, now)
}

func newInitiativesCreateCommand() *cobra.Command {
	var (
		name        string
		summary     string
		description string
		autofix     bool
		tags        []string
		pursuits    []string
		notPlanned  []string
		refs        []string
		asJSON      bool
	)
	cmd := &cobra.Command{
		Use:   "create --name <name> --summary <summary> [flags]",
		Short: "Start an initiative",
		Long: "The initiative is unscored until its benefit is judged and an upkeep pass\n" +
			"places it. --not-planned names each step of its life it will not run, so\n" +
			"`slate next` never offers that step; left out, it plans every step. --ref names a key or URL that it came from, and\n" +
			"`initiatives list --ref` finds it by its prefix.",
		Example: "  slate initiatives create --name \"Ship the tracker\" --summary \"Every project's work lives in it\"\n" +
			"  slate initiatives create --name \"Build day\" --summary \"A day runs from one ordered stack\" --autofix=false\n" +
			"  slate initiatives create --name \"Rename the flag\" --summary \"Every caller reads the new name\" --not-planned design --not-planned retro",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if strings.TrimSpace(name) == "" {
				return goclikit.UsageError(errors.New("--name is required"))
			}
			if strings.TrimSpace(summary) == "" {
				return goclikit.UsageError(errors.New("--summary is required: " + initiativeSummaryHelp))
			}
			if err := refuseBlankRef(refs); err != nil {
				return err
			}
			f := cmd.Flags()
			in := api.InitiativeCreateInput{
				Name: name, Summary: summary, Description: valuedStrFlag(f, "description", &description), Tags: tags, Refs: refs,
			}
			if f.Changed("autofix") {
				in.Autofix = &autofix
			}
			steps, err := notPlannedEdited(f, notPlanned)
			if err != nil {
				return err
			}
			if steps != nil {
				in.NotPlannedSteps = *steps
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if in.Pursuits, err = pursuitNumbers(cmd, client, pursuits); err != nil {
				return err
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.CreateInitiative(ctx, in)
					return err
				})
			}
			written, err := client.CreateInitiative(cmd.Context(), in)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			initiative := written.Initiative
			if err := reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), fmt.Sprintf("Started initiative #%d %q", initiative.Number, initiative.Name)); err != nil {
				return err
			}
			if err := honoredTagWrite(&in.Tags, initiative.Number, initiative.Tags); err != nil {
				return err
			}
			if err := honoredNotPlannedWrite(steps, initiative.Number, api.Strings(initiative.NotPlannedSteps)); err != nil {
				return err
			}
			if err := honoredPursuitWrite(&in.Pursuits, initiative.Number, initiative.Pursuits); err != nil {
				return err
			}
			return honoredRefWrite(refs, initiative.Number, initiative.Refs)
		},
	}
	cmd.Flags().StringVar(&name, "name", "", "Initiative name, unique among active ones (required)")
	cmd.Flags().StringVar(&summary, "summary", "", initiativeSummaryHelp+" (required)")
	cmd.Flags().StringVar(&description, "description", "", "The outcome, and how you will know it is done")
	cmd.Flags().BoolVar(&autofix, "autofix", false, initiativeAutofixHelp)
	cmd.Flags().StringArrayVar(&tags, "tag", nil, tagSetHelp+"; its issues read it too")
	cmd.Flags().StringArrayVar(&pursuits, "pursuit", nil, pursuitSetHelp+"; its issues read it too")
	cmd.Flags().StringArrayVar(&notPlanned, "not-planned", nil, notPlannedSetHelp)
	withFlagValues(cmd, "not-planned", api.InitiativeOptionalSteps...)
	cmd.Flags().StringArrayVar(&refs, "ref", nil, refSetHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newInitiativesEditCommand() *cobra.Command {
	var (
		name        string
		summary     string
		description string
		autofix     bool
		tags        []string
		pursuits    []string
		notPlanned  []string
		benefit     benefitFlags
		asJSON      bool
	)
	cmd := &cobra.Command{
		Use:   "edit <initiative> [flags]",
		Short: "Change an initiative's fields",
		Long: "Update only the fields whose flags you pass. --description \"\" clears it.\n" +
			"--tag, --pursuit and --not-planned each replace the whole set, and --tag \"\",\n" +
			"--pursuit \"\" or --not-planned \"\" empties it; each of its issues reads the new\n" +
			"tags and pursuits as its own too. A step checked before it was marked not\n" +
			"planned stays checked. Status moves through complete, drop, shelve and reopen,\n" +
			"and its place in the queue through its benefit, or a pin.\n" +
			"\n" +
			benefitHelpLong + " An initiative's benefit is judged for its outcome, and\n" +
			"each issue inside it takes its score, unless the issue's own is higher.\n" +
			"\n" +
			"A service's grant asks for slate.records.plan for any field, and for\n" +
			"slate.records.judge for a benefit.",
		Example: "  slate initiatives edit 1491 --autofix=false\n" +
			"  slate initiatives edit 1491 --tag security --pursuit 2983\n" +
			"  slate initiatives edit 1491 --not-planned design --not-planned retro\n" +
			"  slate initiatives edit 1491 --benefit-per-week 40 --benefit-reason \"Every agent reads the order it ranks\"",
		SuggestFor:  editMistakenFor,
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan, scopeRecordsJudge, scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			judgment, err := benefit.judgment(cmd)
			if err != nil {
				return err
			}
			f := cmd.Flags()
			if readFlagIntent(f, "name") == flagClears {
				return goclikit.UsageError(errors.New("--name cannot be emptied — every initiative carries one"))
			}
			if readFlagIntent(f, "summary") == flagClears {
				return goclikit.UsageError(errors.New("--summary cannot be emptied — every initiative carries one"))
			}
			in := api.InitiativeUpdateInput{
				Name:        valuedStrFlag(f, "name", &name),
				Summary:     valuedStrFlag(f, "summary", &summary),
				Description: valuedStrFlag(f, "description", &description),
			}
			if f.Changed("autofix") {
				in.Autofix = &autofix
			}
			tagSet, err := tagsEdited(f, tags)
			if err != nil {
				return err
			}
			in.Tags = tagSet
			if in.NotPlannedSteps, err = notPlannedEdited(f, notPlanned); err != nil {
				return err
			}
			var clear []string
			if readFlagIntent(f, "description") == flagClears {
				clear = append(clear, "description")
			}
			edits := in != (api.InitiativeUpdateInput{}) || len(clear) > 0 || f.Changed("pursuit")
			switch {
			case !edits && judgment == nil:
				return goclikit.UsageError(errors.New(
					"nothing to change — pass at least one of --name/--summary/--description/--autofix/--tag/--pursuit/--not-planned/--benefit-per-week"))
			case !edits:
				narrowGrant(cmd, judgmentGrant...)
				return runJudgment(cmd, *judgment, asJSON, func(_ context.Context, client *api.Client) (int, error) {
					initiative, err := readInitiativeResource(cmd, client, args[0], "metadata.identifiers")
					return recordNumber(initiative.Metadata), err
				})
			case judgment != nil:
				narrowGrant(cmd, scopeRecordsPlan, scopeRecordsJudge)
			default:
				narrowGrant(cmd, scopeRecordsPlan)
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if in.Pursuits, err = pursuitsEdited(cmd, client, f, pursuits); err != nil {
				return err
			}
			return writeInitiativeUpdate(cmd, client, args[0], in, clear, asJSON, "Updated", judgment)
		},
	}
	cmd.Flags().StringVar(&name, "name", "", "New name")
	cmd.Flags().StringVar(&summary, "summary", "", initiativeSummaryHelp)
	cmd.Flags().StringVar(&description, "description", "", "New description (empty clears)")
	cmd.Flags().BoolVar(&autofix, "autofix", false, initiativeAutofixHelp)
	cmd.Flags().StringArrayVar(&tags, "tag", nil, tagReplaceHelp)
	cmd.Flags().StringArrayVar(&pursuits, "pursuit", nil, pursuitReplaceHelp)
	cmd.Flags().StringArrayVar(&notPlanned, "not-planned", nil, notPlannedReplaceHelp)
	withFlagValues(cmd, "not-planned", api.InitiativeOptionalSteps...)
	benefit.register(cmd)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

const initiativeSummaryHelp = "What is true when it is done, on one line of at most 240 characters, in words the name does not use"

const initiativeAutofixHelp = "True opens its issues to an unattended fix; false, where it starts, keeps them for a session"

func runInitiativeUpdate(cmd *cobra.Command, ref string, in api.InitiativeUpdateInput, clear []string, asJSON bool, verb string) error {
	client, err := newAPIClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	return writeInitiativeUpdate(cmd, client, ref, in, clear, asJSON, verb, nil)
}

// writeInitiativeUpdate applies a PATCH, then the benefit judgment where the
// edit carried one, and reports the initiative it left.
func writeInitiativeUpdate(
	cmd *cobra.Command, client *api.Client, ref string, in api.InitiativeUpdateInput, clear []string, asJSON bool, verb string,
	judgment *api.BenefitJudgment,
) error {
	if asJSON {
		return printEditedWrite(cmd, client, judgment, func(ctx context.Context) error {
			_, err := client.UpdateInitiative(ctx, ref, in, clear, issueZone())
			return err
		})
	}
	written, err := cutResource[api.InitiativeResourceWritten](cmd, editedInitiativeFields, func(ctx context.Context) error {
		_, err := client.UpdateInitiative(ctx, ref, in, clear, issueZone())
		return err
	})
	if err != nil {
		return handleArgumentAPIError(err)
	}
	initiative, number := written.Resource, recordNumber(written.Resource.Metadata)
	judged, judgeErr := judgeAfter(cmd, client, number, judgment)
	summary := fmt.Sprintf("%s initiative #%d %q (%s)", verb, number, initiative.Spec.Title, initiative.Status.State)
	if err := reportEdit(cmd, written, api.Effects(written.SideEffects, written.Warnings), summary, judged); err != nil {
		return err
	}
	if judgeErr != nil {
		return judgeErr
	}
	if err := honoredTagWrite(in.Tags, number, initiative.Spec.Tags); err != nil {
		return err
	}
	if err := honoredNotPlannedWrite(in.NotPlannedSteps, number, api.Strings(initiative.Spec.NotPlannedSteps)); err != nil {
		return err
	}
	return honoredPursuitWrite(in.Pursuits, number, initiative.Spec.Pursuits)
}

func newInitiativesCompleteCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "complete <initiative>",
		Short: "Mark an initiative's outcome reached, which hides it",
		Long: "Its issues keep their status, so one still open stays in the queue. It ends\n" +
			"the initiative's claim as completed, and prints whose claim it ended.",
		Example:     "  slate initiatives complete \"Ship the tracker\"",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			completed := "completed"
			return runInitiativeUpdate(cmd, args[0], api.InitiativeUpdateInput{Status: &completed}, nil, asJSON, "Completed")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newInitiativesDropCommand() *cobra.Command {
	var (
		reason string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "drop <initiative> --reason <why>",
		Short: "Close an initiative whose outcome you no longer want",
		Long: "--reason is required. A drop with its reason closes the question, and a bare\n" +
			"drop invites it back. It ends the initiative's claim as dropped, and prints\n" +
			"whose claim it ended.",
		Example:     "  slate initiatives drop \"Rewrite the router\" --reason \"Traefik covers it\"",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			if strings.TrimSpace(reason) == "" {
				return goclikit.UsageError(errors.New("--reason is required — say why it is dropped"))
			}
			dropped := "dropped"
			return runInitiativeUpdate(cmd, args[0], api.InitiativeUpdateInput{Status: &dropped, StatusReason: &reason}, nil, asJSON, "Dropped")
		},
	}
	cmd.Flags().StringVar(&reason, "reason", "", "Why it is dropped (required)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newInitiativesShelveCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "shelve <initiative>",
		Short: "Set an initiative aside for someday, so none of its issues is ready",
		Long: "For work planned in full but not taken on. It moves to --status someday,\n" +
			"out of the active list, and no close is recorded. Its issues keep their\n" +
			"state, but `slate next` leaves them out, so no agent takes them. One\n" +
			"that work outside someday depends on stays in, at that work's place.\n" +
			"It holds no slot, and gives up its name, so a new initiative may take\n" +
			"it. `slate initiatives reopen` makes its issues ready again.",
		Example:     "  slate initiatives shelve \"Measure everything\"",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			someday := "someday"
			return runInitiativeUpdate(cmd, args[0], api.InitiativeUpdateInput{Status: &someday}, nil, asJSON, "Shelved")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newInitiativesReopenCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "reopen <initiative>",
		Short:       "Return a shelved or finished initiative to the active list",
		Long:        "Refused if an active initiative has taken the name in the meantime.",
		Example:     "  slate initiatives reopen \"Ship the tracker\"",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			active := "active"
			return runInitiativeUpdate(cmd, args[0], api.InitiativeUpdateInput{Status: &active}, nil, asJSON, "Reopened")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newInitiativesDeleteCommand() *cobra.Command {
	var (
		yes    bool
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "delete <initiative> [--yes]",
		Short: "Delete an initiative and its claims, leaving its issues in none",
		Long: "Every claim it has had goes with it, live or ended, with a warning when\n" +
			"another holder's live claim was one. It prints each claim it took and each\n" +
			"issue it left in no initiative. Prompts unless --yes.",
		Example:     "  slate initiatives delete \"Ship the tracker\" --yes",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if !yes {
				initiative, err := readInitiativeResource(cmd, client, args[0], "spec.title,status.issue_count")
				if err != nil {
					return handleArgumentAPIError(err)
				}
				if number := recordNumber(initiative.Metadata); !answeredAnother(args[0], number) {
					count := initiative.Status.IssueCount
					question := fmt.Sprintf("Delete initiative #%d %q? Its %d %s will belong to none.",
						number, initiative.Spec.Title, count, plural(count, "issue", "issues"))
					ok, err := confirm(cmd, question)
					if err != nil {
						return err
					}
					if !ok {
						_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Aborted.")
						return nil
					}
				}
			}
			deleted, err := client.DeleteInitiative(cmd.Context(), args[0], issueZone())
			if err != nil {
				return handleAPIError(err)
			}
			summary := fmt.Sprintf("Deleted initiative #%d %q", deleted.Deleted.Number, deleted.Deleted.Title)
			return reportWrite(cmd, asJSON, deleted, api.Effects(deleted.SideEffects, deleted.Warnings), summary)
		},
	}
	cmd.Flags().BoolVarP(&yes, "yes", "y", false, "Skip the confirmation prompt")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

// progressCells is how many cells the list's bar of done over open-and-done spans.
const progressCells = 10

// progressFilled is how many of a bar's cells are filled. Any finished issue
// fills one, and any open issue keeps one empty, so the bar never reads as
// untouched or finished when it is not.
func progressFilled(done, open, cells int) int {
	total := done + open
	if done == 0 || total == 0 {
		return 0
	}
	filled := (done*cells + total/2) / total
	ceiling := cells
	if open > 0 {
		ceiling--
	}
	return min(max(filled, 1), ceiling)
}

// openKinds splits the open issues into the kinds every bar and the RUN column count.
func openKinds(s api.IssueStateCounts, open int) (underWay, blocked, rest int) {
	underWay = s.Running + s.Waiting
	return underWay, s.Blocked, max(open-underWay-s.Blocked, 0)
}

// initiativeStanding is what a row names an initiative by: pinned where a pin
// holds it ahead of every score, its band where it is active, and its status
// otherwise.
func initiativeStanding(initiative api.Initiative) string {
	switch {
	case initiative.Status != "active":
		return initiative.Status
	case initiative.PinnedTS != nil:
		return "pinned"
	}
	return bandCell(string(initiative.EffectiveBand), nil)
}

// initiativeStandingColor is the color of an initiative's standing: its band's
// while it is active and unpinned, and magenta otherwise.
func initiativeStandingColor(p gotermstyle.Palette, initiative api.Initiative) func(string) string {
	if initiative.Status != "active" || initiative.PinnedTS != nil {
		return p.Magenta
	}
	return bandColor(p, string(initiative.EffectiveBand))
}

// initiativeRows renders initiative rows sharing one set of column widths.
type initiativeRows struct {
	palette   gotermstyle.Palette
	clip      bool
	number    int
	done      int
	total     int
	label     int
	showStart bool
}

func newInitiativeRows(out io.Writer, initiatives []api.Initiative, sort string) initiativeRows {
	var numbers, done, totals, labels []string
	for _, initiative := range initiatives {
		numbers = append(numbers, strconv.Itoa(initiative.Number))
		done = append(done, strconv.Itoa(initiative.CompletedCount))
		totals = append(totals, strconv.Itoa(initiative.CompletedCount+initiative.OpenCount))
		labels = append(labels, initiativeStanding(initiative))
	}
	return initiativeRows{
		palette:   gotermstyle.PaletteFor(out),
		clip:      clipsToTerminal(out),
		number:    widest(numbers),
		done:      widest(done),
		total:     widest(totals),
		label:     widest(labels),
		showStart: sort == "newest",
	}
}

// row lays out one initiative. The number, the bar and the fraction never clip,
// because the number is the handle. When the line runs past the terminal the
// repos give way first, keeping a floor, and then the name.
func (r initiativeRows) row(initiative api.Initiative) string {
	p := r.palette
	open, done := initiative.OpenCount, initiative.CompletedCount
	filled := progressFilled(done, open, progressCells)

	cells := []string{"", paint(p.Cyan, strconv.Itoa(initiative.Number), r.number)}
	used := 2 + r.number
	cells = append(cells, paint(initiativeStandingColor(p, initiative), initiativeStanding(initiative), r.label))
	used += 2 + r.label
	if r.showStart {
		cells = append(cells, localDay(initiative.CreatedTS))
		used += 2 + len(dayLayout)
	}
	bar := gotermboard.TallyBar(filled, 0, 0, progressCells-filled).Paint(p)
	fraction := padLeft(strconv.Itoa(done), r.done) + "/" + padRight(strconv.Itoa(done+open), r.total)
	cells = append(cells, bar, fraction)
	used += 2 + progressCells + 2 + r.done + 1 + r.total

	name, repos := initiative.Name, strings.Join(initiative.Repos, ", ")
	if r.clip {
		name, repos = fitNameAndRepos(name, repos, used+2)
	}
	cells = append(cells, name)
	if repos != "" {
		cells = append(cells, p.Blue(repos))
	}
	return strings.Join(cells, "  ")
}

// lines is the initiative's row, and under it, starting where the row's cells
// after the number do, the marks of its steps once any is checked or not planned.
func (r initiativeRows) lines(initiative api.Initiative) string {
	if len(initiative.Steps) == 0 && len(initiative.NotPlannedSteps) == 0 {
		return r.row(initiative)
	}
	return r.row(initiative) + "\n" + strings.Repeat(" ", 4+r.number) + paintedStepMarks(r.palette, initiative.Steps, api.Strings(initiative.NotPlannedSteps))
}

// repoFloor is the least of a clipped repo list kept beside the name, and
// nameFloor the least of the name kept before the repos are dropped for it.
const (
	repoFloor = 12
	nameFloor = 20
)

// fitNameAndRepos clips the name, which starts at column used, and the repo list
// after it to the terminal. The repos give way first, down to repoFloor, then the
// name. Where the name would keep less than nameFloor the repos are dropped, and
// the name takes the line by gotermstyle.Clip's rule, which leaves it whole when
// there is no room to say anything.
func fitNameAndRepos(name, repos string, used int) (string, string) {
	room := gotermstyle.Columns() - used
	nameLen, reposLen := utf8.RuneCountInString(name), utf8.RuneCountInString(repos)
	if repos == "" {
		return gotermstyle.Clip(name, used), ""
	}
	if nameLen+2+reposLen <= room {
		return name, repos
	}
	repoRoom := max(room-nameLen-2, min(reposLen, repoFloor))
	if room-2-repoRoom < min(nameLen, nameFloor) {
		return gotermstyle.Clip(name, used), ""
	}
	name = gotermstyle.Clip(name, used+2+repoRoom)
	return name, gotermstyle.Clip(repos, used+utf8.RuneCountInString(name)+2)
}

// printInitiativesTable prints one row per initiative, each naming its band or
// its status. Each row leads with the number, which every initiative command
// accepts.
func printInitiativesTable(out io.Writer, initiatives []api.Initiative, sort string) {
	if len(initiatives) == 0 {
		_, _ = fmt.Fprintln(out, "No initiatives.")
		return
	}
	rows := newInitiativeRows(out, initiatives, sort)
	for _, initiative := range initiatives {
		_, _ = fmt.Fprintln(out, rows.lines(initiative))
	}
}

func printInitiativeDetail(out io.Writer, initiative api.Initiative, documents []api.DocumentSummary, conditions []api.Condition) {
	p := gotermstyle.PaletteFor(out)
	_, _ = fmt.Fprintf(out, "%s  %s\n", p.Cyan("#"+strconv.Itoa(initiative.Number)), p.Bold(initiative.Name))
	_, _ = fmt.Fprintf(out, "  summary:    %s\n", initiative.Summary)
	status := initiative.Status
	if initiative.ClosedTS != nil {
		status += " (" + localDay(*initiative.ClosedTS) + ")"
	}
	_, _ = fmt.Fprintf(out, "  status:     %s\n", status)
	if len(conditions) > 0 {
		_, _ = fmt.Fprintf(out, "  conditions: %s\n", conditionsLine(p, conditions))
	}
	if reason := strValue(initiative.StatusReason); reason != "" {
		_, _ = fmt.Fprintf(out, "  reason:     %s\n", reason)
	}
	band := bandColor(p, string(initiative.EffectiveBand))(scoreLine(api.Project[api.ScoreStanding](initiative)))
	_, _ = fmt.Fprintf(out, "  band:       %s\n", withPin(band, initiative.PinnedTS, initiative.PinnedBy, nil))
	if !initiative.Autofix {
		_, _ = fmt.Fprintf(out, "  autofix:    off\n")
	}
	_, _ = fmt.Fprintf(out, "  issues:     %d (%d open, %d done, %d canceled)\n",
		initiative.IssueCount, initiative.OpenCount, initiative.CompletedCount, initiative.CanceledCount)
	_, _ = fmt.Fprintf(out, "  repos:      %s\n", repoList(initiative.Repos))
	_, _ = fmt.Fprintf(out, "  steps:      %s\n", paintedStepMarks(p, initiative.Steps, api.Strings(initiative.NotPlannedSteps)))
	_, _ = fmt.Fprintf(out, "  documents:  %s\n", documentsField(documents))
	if len(initiative.Tags) > 0 {
		_, _ = fmt.Fprintf(out, "  tags:       %s\n", strings.Join(initiative.Tags, ", "))
	}
	if len(initiative.Pursuits) > 0 {
		_, _ = fmt.Fprintf(out, "  pursuits:   %s\n", pursuitList(initiative.Pursuits))
	}
	if initiative.Claim != nil {
		_, _ = fmt.Fprintf(out, "  claim:      %s\n", claimNote(*initiative.Claim, time.Now()))
	}
	if note := lastCheckNote(initiative.LastCheck); note != "" {
		_, _ = fmt.Fprintf(out, "  last check: %s\n", note)
	}
	if note := checkRequestNote(initiative.CheckRequest); note != "" {
		_, _ = fmt.Fprintf(out, "  check next: %s\n", note)
	}
	printRecordField(out, "waits on:", initiative.DependsOn)
	printRecordField(out, "waited on:", initiative.WaitingInitiatives)
	if description := strValue(initiative.Description); description != "" {
		_, _ = fmt.Fprintf(out, "\nDescription:\n%s\n", indent(description, "  "))
	}
	printRefs(out, initiative.Refs)
}

// printRecordField prints a record a line under a field's label, the label on
// the first line alone.
func printRecordField(out io.Writer, label string, summaries []api.RecordSummary) {
	for i, summary := range summaries {
		if i > 0 {
			label = ""
		}
		_, _ = fmt.Fprintf(out, "  %-11s %s\n", label, recordSummaryLine(summary))
	}
}
