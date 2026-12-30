package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/config"
)

// defaultClaimMinutes is a day, so a session paused overnight on a question
// still holds its record. A claim whose holder died is freed by `release`.
const defaultClaimMinutes = 1440

const maxClaimMinutes = 10080

var claimHints = []string{
	"List who holds what: slate claims list",
	searchHint,
}

func newClaimsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "claims",
		Short: "Hold, extend, wait on, release and list the claims that say who is working a record",
		Long: "A claim is a lease on one record of any kind: an idea, an initiative or an\n" +
			"issue. It says who is working the record, where, and until when. It holds no\n" +
			"work: the record keeps that. Every claim is kept after it ends, so a record's\n" +
			"claims are its history of who worked it.\n" +
			"\n" +
			"Another holder's live claim refuses a hold, and that is the only refusal.\n" +
			"Every other conflict a hold finds goes through with a warning. A hold opens a\n" +
			"worklog and prints its name, and the claim ending ends it. Nothing extends a\n" +
			"claim but `extend`. Every write that ends or removes a claim names whose it\n" +
			"was. A claim that runs out stops holding its record at once, and ends as\n" +
			"expired at its expiry when the next write finds it.\n" +
			"\n" +
			"A holder parked on something, such as a merge, says so with `wait`, and every\n" +
			"read of the claim shows it until `resume`. A waiting claim still holds its\n" +
			"record.\n" +
			"\n" +
			"`advance` moves a claim from one step of the record's life to another in one\n" +
			"write, and `adopt` takes over the claim of a session that died.",
		Example: "  slate claims hold 412                                       take a record before the first edit on it\n" +
			"  slate claims hold --next                                    take the head of the queue\n" +
			"  slate claims wait 412 --on \"slate#3 to merge\" --kind merge  say what the work is parked on\n" +
			"  slate claims advance 2804 --step build                      end preflight and start the build\n" +
			"  slate claims release 412                                    hand the work back unfinished\n" +
			"  slate claims list                                           every claim held now",
	})
	goclikit.WithRecoveryHints(cmd, claimHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading, newClaimsListCommand())...)
	cmd.AddCommand(inGroup(groupChanging,
		goclikit.WithRecoveryHints(newClaimsHoldCommand(), claimHints...),
		goclikit.WithRecoveryHints(newClaimsExtendCommand(), claimHints...),
		goclikit.WithRecoveryHints(newClaimsWaitCommand(), claimHints...),
		goclikit.WithRecoveryHints(newClaimsResumeCommand(), claimHints...),
		goclikit.WithRecoveryHints(newClaimsAdvanceCommand(), claimHints...),
		goclikit.WithRecoveryHints(newClaimsAdoptCommand(), claimHints...),
		goclikit.WithRecoveryHints(newClaimsReleaseCommand(), claimHints...),
	)...)
	return cmd
}

const narrowedActorHelp = "defaults to the config file's client_id when\n" +
	"SLATE_CLIENT_SECRET is set or token_command hands the token, since the API\n" +
	"takes no other name from a service. Otherwise it is who is running slate:\n" +
	"the Claude Code session, the worker $" + actorWorkerEnv + " names, or user@host."

func newClaimsHoldCommand() *cobra.Command {
	var (
		asJSON  bool
		next    bool
		queue   readyQueueFlags
		holder  string
		minutes int
		step    string
	)
	cmd := &cobra.Command{
		Use:   "hold [<record>]",
		Short: "Hold a claim on a record, or on the next ready issue",
		Long: "Holds a claim on the record named, for --minutes. Another holder's live\n" +
			"claim refuses it, naming them. Everything else goes through, with a\n" +
			"warning on stderr naming what it found about the record and its neighbors,\n" +
			"such as an open dependency or a neighbor another holder claims. --json gives\n" +
			"each warning's code. Holding a record you already hold changes nothing: only\n" +
			"`extend` moves an expiry.\n" +
			"\n" +
			"A claim another holder let run out is ended as expired, and the answer says\n" +
			"so under the line naming the hold.\n" +
			"\n" +
			"The hold opens a worklog on the record and prints its name under the line.\n" +
			"--json gives it as claim.worklog. The Claude Code session joins it, leaving\n" +
			"any other worklog it was in, which is printed too. `slate worklogs` reads it.\n" +
			"\n" +
			stepHelp + "\n" +
			"Holding a record you already hold keeps its worklog's step, and the warning\n" +
			"says how to record another.\n" +
			"\n" +
			"--next holds the first issue at step build that `slate next` would offer you\n" +
			"under the same flags, including the plan of an initiative you hold, in one\n" +
			"request, so two callers asking at once never hold the same issue. A decision\n" +
			"waits on a person, so --type decision is refused: `slate next --step decide`\n" +
			"lists them, and a hold naming one takes it. Finding nothing to hold warns and\n" +
			"exits 0, and the warning names any initiative whose plan it passed over.\n" +
			"\n" +
			"--holder " + narrowedActorHelp + "\n" +
			"The claim also records the Claude Code session from $CLAUDE_CODE_SESSION_ID,\n" +
			"this host, and the working directory.",
		Example: "  slate claims hold 412\n" +
			"  slate claims hold 412 --minutes 60\n" +
			"  slate claims hold 2804 --step design\n" +
			"  slate claims hold --next\n" +
			"  slate claims hold --next --repo webapp --json",
		Args:        cobra.MaximumNArgs(1),
		Annotations: scopesForService(scopeClaimsHold, scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			f := cmd.Flags()
			if !next && len(args) == 0 {
				return goclikit.UsageError(errors.New("name a record to hold, or pass --next to hold the first issue slate next offers: slate claims hold <record> | slate claims hold --next"))
			}
			if next && len(args) == 1 {
				return goclikit.UsageError(errors.New("name a record or pass --next, not both"))
			}
			if !next {
				for _, name := range readyQueueFlagNames() {
					if f.Changed(name) {
						return goclikit.UsageError(fmt.Errorf("--%s narrows the queue --next takes from — a named record is not taken from it", name))
					}
				}
			}
			if err := validStep(step); err != nil {
				return err
			}
			lease, err := claimLease(cmd, holder, minutes)
			if err != nil {
				return err
			}
			lease.Step = nonEmpty(step)
			// Only a --next hold narrowed by tag or pursuit reads back what it took.
			if !next || (queue.tag == "" && queue.pursuit == "") {
				narrowGrant(cmd, scopeClaimsHold)
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			var written api.ClaimWritten
			if next {
				filter, err := queue.filter(cmd)
				if err != nil {
					return err
				}
				written, err = client.HoldNextClaim(cmd.Context(), lease, filter, issueZone())
				if err != nil {
					return handleArgumentAPIError(err)
				}
				if err := heldHonorsFilter(cmd, client, filter, written, lease.Holder); err != nil {
					return err
				}
			} else {
				written, err = client.HoldClaim(cmd.Context(), args[0], lease, issueZone())
				if err != nil {
					return handleArgumentAPIError(err)
				}
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimSummary("Holding", written.Claim, time.Now()))
		},
	}
	f := cmd.Flags()
	f.BoolVar(&next, "next", false, "Hold the head of slate next --step build instead of a named record")
	queue.register(cmd)
	f.StringVar(&holder, "holder", actorIdentity(), "Who holds the claim")
	addClaimMinutesFlag(cmd, &minutes)
	addStepFlag(cmd, &step, "The step of the record's life the hold's worklog performs")
	f.BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

// heldHonorsFilter reads back the issue a --next hold took, because the hold's
// answer names it without its tags and pursuits, and releases it where it
// lacks --tag or is outside --pursuit.
func heldHonorsFilter(cmd *cobra.Command, client *api.Client, filter api.ReadyFilter, written api.ClaimWritten, holder string) error {
	if (filter.Tag == "" && filter.Pursuit == "") || written.Claim == nil {
		return nil
	}
	number := strconv.Itoa(written.Claim.RecordNumber)
	held, err := readIssueResource(cmd, client, number, "status.effective_tags,status.pursuits")
	if err != nil {
		return fmt.Errorf("#%s is held, but reading back whether it honors --tag and --pursuit failed: %w", number, handleAPIError(err))
	}
	refused := honoredGroupings(groupingFilter{tag: filter.Tag, pursuit: filter.Pursuit}, []api.IssueResource{held}, func(issue api.IssueResource) grouped {
		return grouped{number: recordNumber(issue.Metadata), tags: issue.Status.EffectiveTags, pursuits: issue.Status.Pursuits}
	})
	if refused == nil {
		return nil
	}
	if _, err := client.ReleaseClaim(cmd.Context(), number, holder, false, issueZone()); err != nil {
		return fmt.Errorf("%w, and releasing #%s failed: %w", refused, number, handleAPIError(err))
	}
	return fmt.Errorf("%w, and #%s was released", refused, number)
}

func newClaimsExtendCommand() *cobra.Command {
	var (
		asJSON  bool
		holder  string
		minutes int
	)
	cmd := &cobra.Command{
		Use:   "extend <record>",
		Short: "Move your claim's expiry to --minutes from now, never earlier",
		Long: "Refused unless --holder holds the record's claim. A claim of yours that\n" +
			"ran out is held again from now, with a warning that it had run out. A lease\n" +
			"already running past --minutes from now keeps its expiry, with a warning.\n" +
			"\n" +
			"--holder " + narrowedActorHelp,
		Example:     "  slate claims extend 412\n  slate claims extend 412 --minutes 600",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeClaimsHold),
		RunE: func(cmd *cobra.Command, args []string) error {
			if err := validClaimMinutes(minutes); err != nil {
				return err
			}
			holder, err := narrowedActor(cmd, "holder", holder)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.ExtendClaim(cmd.Context(), args[0], holder, minutes, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimSummary("Extended", written.Claim, time.Now()))
		},
	}
	cmd.Flags().StringVar(&holder, "holder", actorIdentity(), "Who holds the claim")
	addClaimMinutesFlag(cmd, &minutes)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newClaimsWaitCommand() *cobra.Command {
	var (
		asJSON    bool
		holder    string
		waitingOn string
		kind      string
	)
	cmd := &cobra.Command{
		Use:   "wait <record> --on <what> --kind <kind>",
		Short: "Mark your claim as waiting on something, such as a merge",
		Long: "The claim still holds its record, so nobody else takes it, and every read of\n" +
			"it shows what it waits on until `resume`. That is how a session starting\n" +
			"blind tells parked work from live work. Waiting on something new ends the\n" +
			"wait before it, printed under the line. Refused unless --holder holds the\n" +
			"record's claim and it has not run out.\n" +
			"\n" +
			"--kind names what answers the wait, so a reader counts the waits on a person\n" +
			"apart from the rest. `slate vocabulary` lists each kind under `claims wait\n" +
			"--kind`, and an unknown one is refused with the known ones named. A wait with\n" +
			"no --kind is refused, because a reader counts an unstated wait beside person.\n" +
			"\n" +
			"--holder " + narrowedActorHelp,
		Example: "  slate claims wait 412 --on \"slate#3 to merge\" --kind merge\n" +
			"  slate claims wait 412 --on \"decision issue 398\" --kind person",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeClaimsHold),
		RunE: func(cmd *cobra.Command, args []string) error {
			if strings.TrimSpace(waitingOn) == "" {
				return goclikit.UsageError(errors.New("--on is required — a wait says what it waits on"))
			}
			if strings.TrimSpace(kind) == "" {
				return goclikit.UsageError(errors.New("--kind is required — a wait names what kind of thing answers it, such as --kind person, and `slate vocabulary` lists each kind"))
			}
			holder, err := narrowedActor(cmd, "holder", holder)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.WaitOnClaim(cmd.Context(), args[0], holder, waitingOn, strings.TrimSpace(kind), issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if err := honoredWaitKind(strings.TrimSpace(kind), written.Claim); err != nil {
				return err
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimWaitSummary(written.Claim, time.Now()))
		},
	}
	cmd.Flags().StringVar(&waitingOn, "on", "", "What the claim waits on (required)")
	cmd.Flags().StringVar(&kind, "kind", "", "What kind of thing answers the wait, such as person, panel or merge, as slate vocabulary lists them (required)")
	cmd.Flags().StringVar(&holder, "holder", actorIdentity(), "Who holds the claim")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newClaimsResumeCommand() *cobra.Command {
	var (
		asJSON bool
		holder string
	)
	cmd := &cobra.Command{
		Use:   "resume <record>",
		Short: "End your claim's wait, so it reads as worked again",
		Long: "This session goes back into the claim's worklog, so its commits are stamped\n" +
			"with it again. A claim waiting on nothing warns, and still takes the session\n" +
			"back. Refused unless --holder holds the record's claim.\n" +
			"\n" +
			"--holder " + narrowedActorHelp,
		Example:     "  slate claims resume 412",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeClaimsHold),
		RunE: func(cmd *cobra.Command, args []string) error {
			holder, err := narrowedActor(cmd, "holder", holder)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.ResumeClaim(cmd.Context(), args[0], holder, agentPlace(os.Getenv(claudeCodeSessionEnv)), issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimSummary("Resumed", written.Claim, time.Now()))
		},
	}
	cmd.Flags().StringVar(&holder, "holder", actorIdentity(), "Who holds the claim")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newClaimsAdvanceCommand() *cobra.Command {
	var (
		asJSON bool
		holder string
		step   string
	)
	cmd := &cobra.Command{
		Use:   "advance <record> --step <step>",
		Short: "Move your claim to another step of the record, ending the one it is on, in one write",
		Long: "Ends the worklog your claim is on, opens one for --step that follows it, and\n" +
			"moves the claim and this session there, all in one transaction. So the record\n" +
			"is never unclaimed between two steps, and no step is left without a worklog.\n" +
			"\n" +
			"A later step ends the worklog finished, which checks its step. An earlier one\n" +
			"ends it moved_back, which checks nothing, so the step left reads as not done.\n" +
			"An open wait ends, as `resume` ends it. A claim of yours that ran out holds\n" +
			"again for the default lease of `slate claims hold`, with a warning that it had\n" +
			"run out.\n" +
			"\n" +
			"Refused on an idea, which `slate ideas promote` moves to design, on a closed\n" +
			"record, where --holder holds no claim on the record, and where the claim is\n" +
			"already at --step. Each refusal names the command that would succeed, or who\n" +
			"holds the record.\n" +
			"\n" +
			"--holder " + narrowedActorHelp,
		Example: "  slate claims advance 2804 --step build\n" +
			"  slate claims advance 2804 --step design      move back, leaving preflight undone",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeClaimsHold),
		RunE: func(cmd *cobra.Command, args []string) error {
			if step == "" {
				return goclikit.UsageError(errors.New("--step is required — name the step the claim moves to, one of: " + strings.Join(api.WorklogSteps, ", ")))
			}
			if err := validStep(step); err != nil {
				return err
			}
			holder, err := narrowedActor(cmd, "holder", holder)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			in := api.ClaimAdvanceInput{Holder: holder, Step: step, Minutes: defaultClaimMinutes, AgentPlace: agentPlace(os.Getenv(claudeCodeSessionEnv))}
			written, err := client.AdvanceClaim(cmd.Context(), args[0], in, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimStepSummary("Advanced", written.Claim, step, time.Now()))
		},
	}
	cmd.Flags().StringVar(&holder, "holder", actorIdentity(), "Who holds the claim")
	addStepFlag(cmd, &step, "The step the claim moves to (required)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newClaimsAdoptCommand() *cobra.Command {
	var (
		asJSON bool
		holder string
		from   string
		step   string
	)
	cmd := &cobra.Command{
		Use:   "adopt <record> --from <session> [--step <step>]",
		Short: "Take over the claim of a session that died, at the step it was on",
		Long: "Ends the claim that --from's session holds on the record as adopted, which\n" +
			"checks nothing, and holds the record for --holder with a worklog that follows\n" +
			"the one ended. This session joins it. All of it is one transaction. A claim\n" +
			"that ran out has already ended as expired at its expiry, and keeps that ending.\n" +
			"\n" +
			"The new worklog takes --step, else the step of the worklog the dead session was\n" +
			"on. Where that worklog already ended, its step is done, so --step names the\n" +
			"next one.\n" +
			"\n" +
			"Refused where the record holds no claim, where by then another session holds\n" +
			"it, and where its worklog ended with no --step named. Only a person adopts,\n" +
			"because only a person can tell that a session is dead, so a service client is\n" +
			"refused.\n" +
			"\n" +
			"--holder defaults to who is running slate: the Claude Code session, the worker\n" +
			"$" + actorWorkerEnv + " names, or user@host.",
		Example: "  slate claims adopt 2804 --from 261e29ae-c059-47af-a34a-3e703076e891\n" +
			"  slate claims adopt 2804 --from 261e29ae-c059-47af-a34a-3e703076e891 --step build",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			if strings.TrimSpace(from) == "" {
				return goclikit.UsageError(errors.New("--from is required — name the session whose claim this takes over"))
			}
			if strings.TrimSpace(holder) == "" {
				return goclikit.UsageError(errors.New("--holder cannot be empty — the claim names who holds it"))
			}
			in := api.ClaimAdoptInput{Holder: holder, FromSession: sessionOfHolder(from), Minutes: defaultClaimMinutes, AgentPlace: agentPlace(os.Getenv(claudeCodeSessionEnv))}
			if step != "" {
				if err := validStep(step); err != nil {
					return err
				}
				in.Step = &step
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.AdoptClaim(cmd.Context(), args[0], in, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if step != "" {
				return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimStepSummary("Adopted", written.Claim, step, time.Now()))
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimSummary("Adopted", written.Claim, time.Now()))
		},
	}
	cmd.Flags().StringVar(&from, "from", "", "The session whose claim this takes over, as its id or the holder name that show prints (required)")
	addStepFlag(cmd, &step, "The step the claim takes, where the dead session's worklog already ended")
	cmd.Flags().StringVar(&holder, "holder", actorIdentity(), "Who holds the claim")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newClaimsReleaseCommand() *cobra.Command {
	var (
		asJSON       bool
		releasedBy   string
		stepFinished bool
	)
	cmd := &cobra.Command{
		Use:   "release <record>",
		Short: "End a record's claim, handing it back unfinished",
		Long: "Ends whoever's claim it is, so a claim left by a session that died is freed\n" +
			"now rather than when it runs out. Releasing another holder's claim goes\n" +
			"through with a warning. A record nobody holds changes nothing and warns.\n" +
			"\n" +
			"The claim's worklog ends released, and its step stays unchecked, because a\n" +
			"release hands the work back unfinished. When the holder finished the step, it\n" +
			"passes --step-finished. The worklog then ends finished, which checks the\n" +
			"step, even where the claim ran out. Pass it only when the step is done.\n" +
			"\n" +
			"--released-by " + narrowedActorHelp,
		Example: "  slate claims release 412                    hand the work back unfinished\n" +
			"  slate claims release 2804 --step-finished   let go once design is done",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeClaimsHold),
		RunE: func(cmd *cobra.Command, args []string) error {
			releasedBy, err := narrowedActor(cmd, "released-by", releasedBy)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.ReleaseClaim(cmd.Context(), args[0], releasedBy, stepFinished, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), claimSummary("Released", written.Claim, time.Now()))
		},
	}
	cmd.Flags().StringVar(&releasedBy, "released-by", actorIdentity(), "Who ended the claim")
	cmd.Flags().BoolVar(&stepFinished, "step-finished", false, "The worklog's step is done, so the release checks it")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

func newClaimsListCommand() *cobra.Command {
	var (
		asJSON bool
		filter api.ClaimFilter
		limit  int
	)
	cmd := &cobra.Command{
		Use:   "list",
		Short: "List claims, latest started first: the live ones by default",
		Long: "Each claim prints its record, its holder and lease, where the holder works:\n" +
			"the host, directory, session and worklog, and what it waits on while it waits.\n" +
			"\n" +
			"--state live is who holds what now. expired is the claims that ran out and\n" +
			"no write has ended yet. ended is history, and all is every claim.\n" +
			"\n" +
			"--holder matches the start of the holder, so claude-code/ is every attended\n" +
			"Claude Code session.",
		Example: "  slate claims list\n" +
			"  slate claims list --holder claude-code/\n" +
			"  slate claims list --record 412 --state all --json\n" +
			"  slate claims list --state all --since 10m --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if filter.State != "" && !slices.Contains(api.ClaimStates, filter.State) {
				return goclikit.UsageError(fmt.Errorf("unknown state %q — one of: %s", filter.State, strings.Join(api.ClaimStates, ", ")))
			}
			var err error
			if filter.ChangedSince, err = readChangedSince(cmd); err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if selectsFields(cmd) {
				return printSelectedAnswer(cmd, func(ctx context.Context) error {
					_, err := client.ListClaims(ctx, filter, limitFlag(cmd))
					return err
				})
			}
			claims, err := client.ListClaims(cmd.Context(), filter, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), claims)
			}
			printClaims(cmd.OutOrStdout(), claims, time.Now())
			return nil
		},
	}
	f := cmd.Flags()
	f.StringVar(&filter.Holder, "holder", "", "Only claims whose holder starts with this")
	f.StringVar(&filter.Record, "record", "", "Only claims on this record, by number")
	f.StringVar(&filter.State, "state", "", "One of: "+strings.Join(api.ClaimStates, ", ")+" (default live)")
	addChangedSinceFlag(cmd, "claims")
	addLimitFlag(cmd, &limit)
	f.BoolVar(&asJSON, "json", false, "Output claims as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

func addClaimMinutesFlag(cmd *cobra.Command, target *int) {
	cmd.Flags().IntVar(target, "minutes", defaultClaimMinutes, "How long the claim holds, 1 to "+strconv.Itoa(maxClaimMinutes))
}

func validClaimMinutes(minutes int) error {
	if minutes < 1 || minutes > maxClaimMinutes {
		return goclikit.UsageError(fmt.Errorf("--minutes %d: a claim lasts 1 to %d minutes", minutes, maxClaimMinutes))
	}
	return nil
}

// narrowedActor is who a claim or worklog write names. The API narrows a
// service to its own client id on those writes, so a service run defaults to
// that rather than to actorIdentity. A file handing tokens through
// token_command needs no client_id to read, so one without it is told to add
// it rather than that the flag is empty.
func narrowedActor(cmd *cobra.Command, flag, value string) (string, error) {
	if !cmd.Flags().Changed(flag) {
		if deployment, err := config.Load(cmd.Context(), apiOverride); config.IsService() || deployment.HandsTokens() {
			if err != nil {
				return "", handleAPIError(err)
			}
			if deployment.HandsTokens() && strings.TrimSpace(deployment.ClientID.Value) == "" {
				return "", goclikit.UsageError(fmt.Errorf(
					"--%s: %s hands tokens through token_command but names no client_id, which a write names as who made it; add client_id = %q to it, or pass --%s",
					flag, deployment.Path, config.DefaultClientID(), flag))
			}
			value = deployment.ClientID.Value
		}
	}
	if strings.TrimSpace(value) == "" {
		return "", goclikit.UsageError(fmt.Errorf("--%s cannot be empty — the write names who made it", flag))
	}
	return value, nil
}

// claimLease is the hold's holder and length, with where the holder works.
func claimLease(cmd *cobra.Command, holder string, minutes int) (api.ClaimLease, error) {
	if err := validClaimMinutes(minutes); err != nil {
		return api.ClaimLease{}, err
	}
	holder, err := narrowedActor(cmd, "holder", holder)
	if err != nil {
		return api.ClaimLease{}, err
	}
	place := agentPlace(os.Getenv(claudeCodeSessionEnv))
	return api.ClaimLease{Holder: holder, Minutes: minutes, Session: place.Session, Host: place.Host, Directory: place.Directory}, nil
}

// claudeCodeSessionEnv is where Claude Code names the session running slate.
const claudeCodeSessionEnv = "CLAUDE_CODE_SESSION_ID"

// agentPlace is the agent session named, with this host and working directory.
func agentPlace(session string) api.AgentPlace {
	place := api.AgentPlace{Session: nonEmpty(session)}
	if host, err := os.Hostname(); err == nil {
		place.Host = nonEmpty(host)
	}
	if directory, err := os.Getwd(); err == nil {
		place.Directory = nonEmpty(directory)
	}
	return place
}

func nonEmpty(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

// claimSummary is the line naming what a claim write did. A write that found
// nothing to hold or release has no claim, and its warning says so.
func claimSummary(verb string, claim *api.ClaimOnRecord, now time.Time) string {
	if claim == nil {
		return ""
	}
	line := fmt.Sprintf("%s #%d %s", verb, claim.Record.Number, claim.Record.Title)
	if claim.EndedTS != nil {
		return line + ", held by " + claim.Holder
	}
	return line + " as " + claim.Holder + " until " + localClock(claim.ExpiresTS, now)
}

// claimStepSummary is claimSummary's line, naming the step the claim moved to
// and its worklog.
func claimStepSummary(verb string, claim *api.ClaimOnRecord, step string, now time.Time) string {
	line := claimSummary(verb, claim, now)
	if line == "" {
		return ""
	}
	return line + ", at " + step + " in worklog " + strValue(claim.Worklog)
}

// claimWaitSummary is the line naming what a claim waits on, and that it
// still holds its record.
func claimWaitSummary(claim *api.ClaimOnRecord, now time.Time) string {
	if claim == nil || claim.Waiting == nil {
		return claimSummary("Holding", claim, now)
	}
	return fmt.Sprintf("#%d %s waits on %s, held by %s until %s",
		claim.Record.Number, claim.Record.Title, waitedOn(*claim.Waiting), claim.Holder, localClock(claim.ExpiresTS, now))
}

// honoredWaitKind refuses a wait whose answer carries another kind than the
// --kind it was sent, as an API from before wait kinds drops it and answers as
// though it stored it. An empty want sent none, so there is nothing to check.
func honoredWaitKind(want string, claim *api.ClaimOnRecord) error {
	if want == "" || claim == nil || claim.Waiting == nil || claim.Waiting.Kind == want {
		return nil
	}
	carried := claim.Waiting.Kind
	if carried == "" {
		carried = "no kind"
	}
	return fmt.Errorf("the API ignored --kind: #%d was written waiting on %s with %s rather than %s, so it predates wait kinds",
		claim.Record.Number, claim.Waiting.WaitingOn, carried, want)
}

// waitedOn is what a wait waits on, with its kind beside it where the API
// answered one.
func waitedOn(wait api.ClaimWait) string {
	if wait.Kind == "" {
		return wait.WaitingOn
	}
	return wait.WaitingOn + " (" + wait.Kind + ")"
}

// claimNote says who holds a record's claim and until when, and what it
// waits on while it waits.
func claimNote(claim api.Claim, now time.Time) string {
	if claim.State != api.ClaimStateLive {
		return "claim by " + claim.Holder + " expired"
	}
	note := "claimed by " + claim.Holder + " until " + localClock(claim.ExpiresTS, now)
	if wait := claim.Waiting; wait != nil {
		note += ", waiting on " + waitedOn(*wait) + " since " + localClock(wait.StartedTS, now)
	}
	return note
}

// claimWhere is where a claim's holder works: the host and directory, the
// session where the holder does not already name it, and the worklog the
// hold opened.
func claimWhere(claim api.Claim) string {
	var parts []string
	if place := strings.Trim(strValue(claim.Host)+":"+strValue(claim.Directory), ":"); place != "" {
		parts = append(parts, place)
	}
	if session := strValue(claim.Session); session != "" && !strings.HasSuffix(claim.Holder, session) {
		parts = append(parts, "session "+session)
	}
	if worklog := strValue(claim.Worklog); worklog != "" {
		parts = append(parts, "worklog "+worklog)
	}
	return strings.Join(parts, ", ")
}

// claimSpan says when a claim held its record and how it stopped.
func claimSpan(claim api.Claim, now time.Time) string {
	started := localClock(claim.StartedTS, now)
	switch {
	case claim.EndedTS != nil:
		span := started + " to " + localClock(*claim.EndedTS, now) + ", " + strValue(claim.Ending)
		if by := strValue(claim.EndedBy); by != "" && by != claim.Holder {
			span += " by " + by
		}
		return span
	case claim.State == api.ClaimStateExpired:
		return started + ", ran out " + localClock(claim.ExpiresTS, now)
	default:
		return started + ", holds until " + localClock(claim.ExpiresTS, now)
	}
}

func printClaimHistory(out io.Writer, claims []api.Claim, now time.Time) {
	for _, claim := range claims {
		line := "  " + claim.Holder + "  " + claimSpan(claim, now)
		if worklog := strValue(claim.Worklog); worklog != "" {
			line += ", worklog " + worklog
		}
		if wait := claim.Waiting; wait != nil {
			line += ", waiting on " + waitedOn(*wait) + " since " + localClock(wait.StartedTS, now)
		}
		_, _ = fmt.Fprintln(out, line)
	}
}

// printClaims gives each claim a block: the record, then who holds it and
// for how long, then where the holder works, then what it waits on. Where a
// holder works runs too wide for a table column.
func printClaims(out io.Writer, claims []api.ClaimOnRecord, now time.Time) {
	if len(claims) == 0 {
		_, _ = fmt.Fprintln(out, "No claims.")
		return
	}
	for i, claim := range claims {
		if i > 0 {
			_, _ = fmt.Fprintln(out)
		}
		_, _ = fmt.Fprintf(out, "#%d %s  %s\n", claim.Record.Number, claim.Record.Kind, claim.Record.Title)
		_, _ = fmt.Fprintf(out, "  %s  %s\n", claim.Holder, claimSpan(api.Project[api.Claim](claim), now))
		if where := claimWhere(api.Project[api.Claim](claim)); where != "" {
			_, _ = fmt.Fprintf(out, "  in %s\n", where)
		}
		if wait := claim.Waiting; wait != nil {
			_, _ = fmt.Fprintf(out, "  waiting on %s since %s\n", waitedOn(*wait), localClock(wait.StartedTS, now))
		}
	}
}
