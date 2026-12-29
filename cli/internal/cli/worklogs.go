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

var worklogHints = []string{
	"List the live worklogs: slate worklogs list",
	"Name the worklog this session is in: slate worklogs current",
}

const agentSessionHelp = "The agent session (default $" + claudeCodeSessionEnv + ")"

func newWorklogsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "worklogs",
		Short: "Read and record each go at a record: its sessions, commits, pull requests and ending",
		Long: "A worklog is one go at one record, named under its number: 1991.2 is the\n" +
			"second worklog on 1991. Holding a claim opens one and prints its name, and the\n" +
			"claim ending ends it. `start` opens one with no claim, for discussing an idea or\n" +
			"an initiative, and `finish` ends one by hand.\n" +
			"\n" +
			"A session joins worklogs for spans of time, one at a time. Holding a claim,\n" +
			"resuming one, starting a worklog or joining one moves it, and the answer names\n" +
			"the worklog it left. `current` prints the worklog the session is in, for a\n" +
			"commit hook to stamp as the trailer `Worklog: 1991.2`. `link` records the\n" +
			"commit, pull request or landing it produced.",
		Example: "  slate worklogs current                                             the worklog this session is in\n" +
			"  slate worklogs link --commit \"$(git rev-parse HEAD)\" --repo slate  record the commit it made\n" +
			"  slate worklogs list                                                what is under way now\n" +
			"  slate worklogs show 1991.2                                         its sessions, links and claim",
	})
	goclikit.WithRecoveryHints(cmd, worklogHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading,
		newWorklogsListCommand(),
		goclikit.WithRecoveryHints(newWorklogsShowCommand(), worklogHints...),
		newWorklogsCurrentCommand(),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		goclikit.WithRecoveryHints(newWorklogsStartCommand(), worklogHints...),
		goclikit.WithRecoveryHints(newWorklogsJoinCommand(), worklogHints...),
		goclikit.WithRecoveryHints(newWorklogsLinkCommand(), worklogHints...),
		goclikit.WithRecoveryHints(newWorklogsEditCommand(), worklogHints...),
		goclikit.WithRecoveryHints(newWorklogsFinishCommand(), worklogHints...),
	)...)
	return cmd
}

func newWorklogsListCommand() *cobra.Command {
	var (
		asJSON bool
		filter api.WorklogFilter
		limit  int
	)
	cmd := &cobra.Command{
		Use:   "list",
		Short: "List worklogs, latest first: the live ones by default",
		Long: "--state live is what is under way now. expired is the worklogs whose claim ran\n" +
			"out and no write has ended yet. ended is history, and all is every worklog.\n" +
			"live and all list the latest started first, and expired and ended the latest to\n" +
			"stop first, so --limit keeps what ran out or ended most recently.\n" +
			"STAGE is the furthest it reached: started, planned once it wrote a plan\n" +
			"document, then committed, pull_request and landed as its links reach them.",
		Example: "  slate worklogs list\n" +
			"  slate worklogs list --record 1991 --state all\n" +
			"  slate worklogs list --session \"$CLAUDE_CODE_SESSION_ID\" --state all --json\n" +
			"  slate worklogs list --state all --since 10m --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if filter.State != "" && !slices.Contains(api.WorklogStates, filter.State) {
				return goclikit.UsageError(fmt.Errorf("unknown state %q — one of: %s", filter.State, strings.Join(api.WorklogStates, ", ")))
			}
			var err error
			if filter.ChangedSince, err = readChangedSince(cmd); err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.ListWorklogs(ctx, filter, limitFlag(cmd))
					return err
				})
			}
			worklogs, err := client.ListWorklogs(cmd.Context(), filter, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			printWorklogsTable(cmd.OutOrStdout(), worklogs, time.Now())
			return nil
		},
	}
	f := cmd.Flags()
	f.StringVar(&filter.Record, "record", "", "Only worklogs on this record, by number")
	f.StringVar(&filter.Session, "session", "", "Only worklogs this agent session joined")
	f.StringVar(&filter.State, "state", "", "One of: "+strings.Join(api.WorklogStates, ", ")+" (default live)")
	addChangedSinceFlag(cmd, "worklogs")
	addLimitFlag(cmd, &limit)
	f.BoolVar(&asJSON, "json", false, resourceListJSONHelp)
	addFieldsFlag(cmd)
	return cmd
}

func newWorklogsShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "show <worklog>",
		Short:       "Show a worklog with its sessions' spans, links, claim and waits",
		Example:     "  slate worklogs show 1991.2\n  slate worklogs show 1991.2 --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.GetWorklog(ctx, args[0])
					return err
				})
			}
			worklog, err := client.GetWorklog(cmd.Context(), args[0])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			printWorklogDetail(cmd.OutOrStdout(), worklog, nil, time.Now())
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the worklog as its resource, as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

func newWorklogsCurrentCommand() *cobra.Command {
	var (
		asJSON  bool
		session string
	)
	cmd := &cobra.Command{
		Use:   "current",
		Short: "Print the name of the worklog this session is in, or nothing",
		Long: "Prints the live worklog's name alone on a line, for a commit-msg hook to stamp\n" +
			"as the trailer `Worklog: <name>`. A session in no worklog, or in one whose claim\n" +
			"ran out or ended, prints nothing and exits 0. So does a run naming no session.\n" +
			"--json prints the worklog as its resource, or null.",
		Example: "  slate worklogs current\n" +
			"  name=$(slate worklogs current) && [ -n \"$name\" ] &&\n" +
			"    git interpret-trailers --in-place --if-exists doNothing --trailer \"Worklog: $name\" \"$1\"",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if strings.TrimSpace(session) == "" {
				if asJSON {
					_, _ = fmt.Fprintln(cmd.OutOrStdout(), "null")
				}
				return nil
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.CurrentWorklog(ctx, session)
					return err
				})
			}
			worklog, err := client.CurrentWorklog(cmd.Context(), session)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if worklog != nil {
				_, _ = fmt.Fprintln(cmd.OutOrStdout(), worklog.Name)
			}
			return nil
		},
	}
	addActingSessionFlag(cmd.Flags(), &session, agentSessionHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the worklog as its resource, or null, as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

func newWorklogsStartCommand() *cobra.Command {
	var (
		asJSON   bool
		session  string
		openedBy string
		step     string
	)
	cmd := &cobra.Command{
		Use:   "start <record>",
		Short: "Open a worklog on a record with no hold, and put this session in it",
		Long: "For a go at a record no hold opens, such as discussing an idea. The next step\n" +
			"of a record this session holds is `slate claims advance`, which ends the step\n" +
			"before it in the same write.\n" +
			"\n" +
			"This session joins the worklog `start` opens, leaving any other worklog it\n" +
			"was in, which is printed under the line. Where this session holds\n" +
			"the record's claim, the claim moves to the new worklog, so releasing the\n" +
			"claim ends it. Each worklog already open on the record goes through with a\n" +
			"warning, since joining it may be what you meant. Completing, canceling,\n" +
			"dropping or promoting the record ends it, as does `finish`.\n" +
			"\n" +
			stepHelp + "\n" +
			"\n" +
			"--opened-by " + narrowedActorHelp,
		Example: "  slate worklogs start 1860\n" +
			"  slate worklogs start 2072 --step build",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeWorklogsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			if err := validStep(step); err != nil {
				return err
			}
			openedBy, err := narrowedActor(cmd, "opened-by", openedBy)
			if err != nil {
				return err
			}
			in := api.WorklogStartInput{Record: args[0], OpenedBy: openedBy, AgentPlace: agentPlace(session)}
			in.Step = nonEmpty(step)
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.StartWorklog(ctx, in, issueZone())
					return err
				})
			}
			written, err := client.StartWorklog(cmd.Context(), in, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), worklogLine("Started", written.Worklog))
		},
	}
	f := cmd.Flags()
	addStepFlag(cmd, &step, "The step of the record's life this worklog performs")
	addActingSessionFlag(f, &session, agentSessionHelp+"; empty puts no session in it")
	f.StringVar(&openedBy, "opened-by", actorIdentity(), "Who opened it")
	f.BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newWorklogsJoinCommand() *cobra.Command {
	var (
		asJSON  bool
		session string
	)
	cmd := &cobra.Command{
		Use:   "join <worklog>",
		Short: "Put this session in a worklog, leaving the one it was in",
		Long: "A session is in one worklog at a time. Joining ends its span in any other,\n" +
			"which is printed under the line. Use it to work a worklog another session\n" +
			"opened, or one `start` opened. Holding or resuming a claim returns the session\n" +
			"to that claim's worklog. Where this session holds the record's claim, the\n" +
			"claim moves to the worklog joined, even one the session was in already.\n" +
			"Refused when the worklog ended, or its claim ran out or ended. A service\n" +
			"joins only a worklog its client opened, unless its token holds\n" +
			"slate.worklogs.observe, which is for a session that commits nothing.",
		Example:     "  slate worklogs join 1991.2",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeWorklogsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			if strings.TrimSpace(session) == "" {
				return goclikit.UsageError(errors.New("--session is required outside Claude Code — a worklog is joined by a session"))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.JoinWorklog(ctx, args[0], agentPlace(session), issueZone())
					return err
				})
			}
			written, err := client.JoinWorklog(cmd.Context(), args[0], agentPlace(session), issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), worklogLine("Session "+session+" is in", written.Worklog))
		},
	}
	addActingSessionFlag(cmd.Flags(), &session, agentSessionHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newWorklogsLinkCommand() *cobra.Command {
	var (
		asJSON          bool
		commit, pr, ref string
		repo, session   string
		linkedBy        string
		paths           []string
	)
	cmd := &cobra.Command{
		Use:   "link [<worklog>] (--commit <sha> | --pr <url> | --landed <ref>)",
		Short: "Record a commit, pull request or landing a worklog produced",
		Long: "slate stores the ref as given and never follows it. A landing is a commit or a\n" +
			"pull request reaching the main branch. A ref the worklog already links changes\n" +
			"nothing and warns. A worklog that ended still takes a link, since a pull request\n" +
			"lands after the claim that made it is done.\n" +
			"\n" +
			"A commit with --repo grows its issue's footprint: a repo the issue does not\n" +
			"reach joins it by the commit's sha, and each --path that no path of that repo\n" +
			"covers joins that repo's paths. A path the API refuses is left out, named in\n" +
			"a warning, and the link still lands. On a repo the issue reaches, a commit\n" +
			"naming no path its member lacks, as a merge does, changes nothing. On a repo\n" +
			"it does not reach, the repo still joins, with no paths. --path names a file\n" +
			"the commit changed, from its repo's root.\n" +
			"\n" +
			"With no worklog named, it links to the one this session is in, as `current`\n" +
			"prints it, and a session in none is refused. A post-commit hook reads `current`\n" +
			"first and links only when it printed a name, so a commit outside any worklog\n" +
			"prints nothing.\n" +
			"\n" +
			"--linked-by " + narrowedActorHelp,
		Example: "  slate worklogs link --commit \"$(git rev-parse HEAD)\" --repo slate\n" +
			"  slate worklogs link --commit \"$(git rev-parse HEAD)\" --repo slate --path cli/internal/cli/worklogs.go\n" +
			"  name=$(slate worklogs current) && [ -n \"$name\" ] &&\n" +
			"    slate worklogs link \"$name\" --commit \"$(git rev-parse HEAD)\" >/dev/null\n" +
			"  slate worklogs link 1991.2 --pr https://github.com/datapointchris/slate/pull/3\n" +
			"  slate worklogs link 1991.2 --landed 4fca8f1 --repo slate",
		Args:        cobra.MaximumNArgs(1),
		Annotations: scopesForService(scopeRecordsRead, scopeWorklogsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			f := cmd.Flags()
			var named []string
			in := api.WorklogLinkInput{Session: nonEmpty(session)}
			for _, flag := range []struct{ name, kind, value string }{
				{"commit", api.WorklogLinkCommit, commit},
				{"pr", api.WorklogLinkPullRequest, pr},
				{"landed", api.WorklogLinkLanding, ref},
			} {
				if f.Changed(flag.name) {
					named = append(named, "--"+flag.name)
					in.Kind, in.Ref = flag.kind, strings.TrimSpace(flag.value)
				}
			}
			if len(named) != 1 {
				return goclikit.UsageError(errors.New("pass exactly one of --commit, --pr or --landed"))
			}
			if in.Ref == "" {
				return goclikit.UsageError(fmt.Errorf("%s cannot be empty — a link names what it links", named[0]))
			}
			if err := validateRepoFlag(cmd, repo); err != nil {
				return err
			}
			in.Repo = nonEmpty(repo)
			if len(paths) > 0 && (in.Kind != api.WorklogLinkCommit || in.Repo == nil) {
				return goclikit.UsageError(errors.New("--path names a commit's changed files in its repo, so it goes with --commit and --repo"))
			}
			in.Paths = paths
			linkedBy, err := narrowedActor(cmd, "linked-by", linkedBy)
			if err != nil {
				return err
			}
			in.LinkedBy = linkedBy
			// Only a link naming no worklog reads which one the session is in.
			if len(args) == 1 {
				narrowGrant(cmd, scopeWorklogsWrite)
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			var name string
			if len(args) == 1 {
				name = args[0]
			} else {
				current, err := sessionWorklog(cmd, client, session)
				if err != nil {
					return err
				}
				name = current.Name
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.LinkWorklog(ctx, name, in, issueZone())
					return err
				})
			}
			written, err := client.LinkWorklog(cmd.Context(), name, in, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			summary := fmt.Sprintf("Worklog %s links %s %s", written.Worklog.Name, strings.ReplaceAll(in.Kind, "_", " "), in.Ref)
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), summary)
		},
	}
	f := cmd.Flags()
	f.StringVar(&commit, "commit", "", "A commit's sha")
	f.StringVar(&pr, "pr", "", "A pull request's URL")
	f.StringVar(&ref, "landed", "", "The commit or pull request that reached the main branch")
	f.StringVar(&repo, "repo", "", "The repo it is in")
	f.StringArrayVar(&paths, "path", nil, "A file the commit changed, from its repo's root (repeatable; with --commit and --repo)")
	addActingSessionFlag(f, &session, agentSessionHelp+", which made it")
	f.StringVar(&linkedBy, "linked-by", actorIdentity(), "Who linked it")
	f.BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// sessionWorklog is the live worklog the session is in, refused when it is in
// none, since a link with nowhere to go would be dropped.
func sessionWorklog(cmd *cobra.Command, client *api.Client, session string) (*api.Worklog, error) {
	if strings.TrimSpace(session) == "" {
		return nil, goclikit.UsageError(errors.New("name a worklog — no session is running, so there is no current one"))
	}
	worklog, err := client.CurrentWorklog(cmd.Context(), session)
	if err != nil {
		return nil, handleArgumentAPIError(err)
	}
	if worklog == nil {
		return nil, goclikit.UsageError(fmt.Errorf("name a worklog — session %s is in none", session))
	}
	return worklog, nil
}

func newWorklogsEditCommand() *cobra.Command {
	var (
		asJSON bool
		step   string
	)
	cmd := &cobra.Command{
		Use:   "edit <worklog> --step <step>",
		Short: "Set the step of its record's life a worklog performed",
		Long:  stepHelp + " --step \"\" clears it, so a wrong step is corrected or taken off.",
		Example: "  slate worklogs edit 1991.2 --step design\n" +
			"  slate worklogs edit 1991.2 --step \"\"",
		SuggestFor:  editMistakenFor,
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeWorklogsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			var edit api.WorklogEdit
			if cmd.Flags().Changed("step") {
				if err := validStep(step); err != nil {
					return err
				}
				edit.Step = &step
			}
			if edit.Step == nil {
				return goclikit.UsageError(errors.New("nothing to change — pass --step"))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.EditWorklog(ctx, args[0], edit)
					return err
				})
			}
			written, err := client.EditWorklog(cmd.Context(), args[0], edit)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), worklogLine("Updated", written.Worklog))
		},
	}
	addStepFlag(cmd, &step, "The step it performed (empty clears)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newWorklogsFinishCommand() *cobra.Command {
	var (
		asJSON     bool
		finishedBy string
	)
	cmd := &cobra.Command{
		Use:   "finish <worklog>",
		Short: "End a worklog by hand, with every span still open in it",
		Long: "Its outcome is finished. A claim whose hold opened it keeps holding its record,\n" +
			"with a warning: release the claim to let the record go. A worklog already\n" +
			"ended changes nothing and warns.\n" +
			"\n" +
			"--finished-by " + narrowedActorHelp,
		Example:     "  slate worklogs finish 1860.1",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeWorklogsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			finishedBy, err := narrowedActor(cmd, "finished-by", finishedBy)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.FinishWorklog(ctx, args[0], finishedBy, issueZone())
					return err
				})
			}
			written, err := client.FinishWorklog(cmd.Context(), args[0], finishedBy, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), worklogLine("Finished", written.Worklog))
		},
	}
	cmd.Flags().StringVar(&finishedBy, "finished-by", actorIdentity(), "Who finished it")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// stepHelp says what a step is, for each command whose --step names one.
const stepHelp = "--step names the step of the record's life the worklog performs, which\n" +
	"`slate vocabulary` lists in order. A step is checked on the record once that\n" +
	"worklog ends, unless its claim ran out or was adopted, `slate claims advance`\n" +
	"moved back from it, or the record was dropped or canceled.\n" +
	"`slate show` of an initiative prints its steps with its idea's."

func addStepFlag(cmd *cobra.Command, step *string, usage string) {
	cmd.Flags().StringVar(step, "step", "", usage+", one of: "+strings.Join(api.WorklogSteps, ", "))
	withFlagValues(cmd, "step", api.WorklogSteps...)
}

func validStep(step string) error {
	if step == "" || slices.Contains(api.WorklogSteps, step) {
		return nil
	}
	return goclikit.UsageError(fmt.Errorf("unknown step %q — one of: %s", step, strings.Join(api.WorklogSteps, ", ")))
}

func worklogLine(verb string, worklog api.Worklog) string {
	return fmt.Sprintf("%s worklog %s, #%d %s", verb, worklog.Name, worklog.RecordNumber, worklog.Record.Title)
}

// worklogState is the state with the outcome an ended worklog reached.
func worklogState(worklog api.Worklog) string {
	if outcome := strValue(worklog.Outcome); outcome != "" {
		return string(worklog.State) + " " + outcome
	}
	return string(worklog.State)
}

// spanTimes says when a span or wait began, and when it ended or that it has not.
func spanTimes(started time.Time, ended *time.Time, now time.Time, ongoing string) string {
	if ended == nil {
		return localClock(started, now) + ", " + ongoing
	}
	return localClock(started, now) + " to " + localClock(*ended, now)
}

func distinctSessions(spans []api.WorklogSpan) int {
	seen := map[string]bool{}
	for _, span := range spans {
		seen[span.Session] = true
	}
	return len(seen)
}

func printWorklogsTable(out io.Writer, worklogs []api.Worklog, now time.Time) {
	if len(worklogs) == 0 {
		_, _ = fmt.Fprintln(out, "No worklogs.")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "WORKLOG\tSTATE\tSTEP\tSTAGE\tSTARTED\tSESSIONS\tTITLE")
	for _, worklog := range worklogs {
		_, _ = fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%d\t%s\n", worklog.Name, worklogState(worklog), orDash(strValue(worklog.Step)), worklog.Stage,
			localClock(worklog.StartedTS, now), distinctSessions(worklog.Spans), worklog.Record.Title)
	}
	_ = tw.Flush()
}

func printWorklogDetail(out io.Writer, worklog api.Worklog, conditions []api.Condition, now time.Time) {
	p := gotermstyle.PaletteFor(out)
	_, _ = fmt.Fprintf(out, "%s  %s %s\n", p.Cyan(worklog.Name), p.Cyan("#"+strconv.Itoa(worklog.RecordNumber)), p.Bold(worklog.Record.Title))
	_, _ = fmt.Fprintf(out, "  state:     %s, %s\n", worklogState(worklog), worklog.Stage)
	if len(conditions) > 0 {
		_, _ = fmt.Fprintf(out, "  conditions: %s\n", conditionsLine(p, conditions))
	}
	_, _ = fmt.Fprintf(out, "  opened:    %s by %s\n", localClock(worklog.StartedTS, now), worklog.OpenedBy)
	if worklog.Claim != nil {
		_, _ = fmt.Fprintf(out, "  claim:     %s\n", claimSpan(*worklog.Claim, now))
	}
	if step := strValue(worklog.Step); step != "" {
		_, _ = fmt.Fprintf(out, "  step:      %s\n", step)
	}
	if follows := strValue(worklog.Follows); follows != "" {
		_, _ = fmt.Fprintf(out, "  follows:   %s\n", follows)
	}
	if worklog.EndedTS != nil {
		ended := localClock(*worklog.EndedTS, now)
		if by := strValue(worklog.EndedBy); by != "" {
			ended += " by " + by
		}
		_, _ = fmt.Fprintf(out, "  ended:     %s\n", ended)
	}
	if worklog.Amounts != nil {
		_, _ = fmt.Fprintf(out, "  spent:     %s\n", spentLine(api.AmountsOf(worklog.Amounts)))
	}
	if len(worklog.Spans) > 0 {
		_, _ = fmt.Fprintf(out, "\nSessions (%d):\n", len(worklog.Spans))
		for _, span := range worklog.Spans {
			line := "  " + span.Session + "  " + spanTimes(span.StartedTS, span.EndedTS, now, "still in it")
			if directory := strValue(span.Directory); directory != "" {
				line += "  " + directory
			}
			_, _ = fmt.Fprintln(out, line)
		}
	}
	if len(worklog.Links) > 0 {
		_, _ = fmt.Fprintf(out, "\nLinks (%d):\n", len(worklog.Links))
		tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
		for _, link := range worklog.Links {
			_, _ = fmt.Fprintf(tw, "  %s\t%s\t%s\t%s by %s\n",
				link.Kind, link.Ref, orDash(strValue(link.Repo)), localClock(link.LinkedTS, now), link.LinkedBy)
		}
		_ = tw.Flush()
	}
	if len(worklog.Waits) > 0 {
		_, _ = fmt.Fprintf(out, "\nWaits (%d):\n", len(worklog.Waits))
		for _, wait := range worklog.Waits {
			_, _ = fmt.Fprintf(out, "  %s  %s\n", waitedOn(wait), spanTimes(wait.StartedTS, wait.EndedTS, now, "still waiting"))
		}
	}
	if len(worklog.DocumentVersions) > 0 {
		_, _ = fmt.Fprintf(out, "\nDocuments written (%d):\n", len(worklog.DocumentVersions))
		for _, version := range worklog.DocumentVersions {
			_, _ = fmt.Fprintf(out, "  %s version %d  %s  %s\n", version.Address, version.Version, version.Kind, localClock(version.WrittenTS, now))
		}
	}
}
