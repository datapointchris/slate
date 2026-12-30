package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/prompt"
	"github.com/datapointchris/slate/cli/internal/repos"
)

// createStatuses are where a new issue may start: incoming until someone
// accepts it, or accepted.
var createStatuses = api.IssueCreateStatuses

// unclosedStatuses are the states complete and cancel act on: every status that
// --status lists but the closed ones and all.
var unclosedStatuses = slices.DeleteFunc(slices.Clone(api.IssueStatuses), func(status string) bool {
	return status == api.IssueStatusAll || api.IssueClosed(status)
})

// --- Create ---

// issueCreateFields is the record `issues create` builds, in the order it asks.
// The initiatives, labels and tags are read from the API because each changes
// without this file changing. used says which fields a flag or the form fills,
// and a list that fills none of them is not read, because a service that files
// an issue may hold no read scope. root is the command tree, which the refusal
// of a label or tag while none exist names its fix from.
func issueCreateFields(ctx context.Context, client *api.Client, root *cobra.Command, used func(key string) bool) ([]prompt.Field, error) {
	var (
		vocabulary api.Vocabulary
		listed     []api.Initiative
		err        error
	)
	if used("label") || used("tag") {
		if vocabulary, err = client.GetVocabulary(ctx); err != nil {
			return nil, err
		}
	}
	if used("initiative") {
		// A someday initiative takes issues as an active one does, and the API's
		// default list holds only the active ones.
		if listed, err = client.ListInitiatives(ctx, api.InitiativeFilter{Status: "all"}, nil); err != nil {
			return nil, err
		}
	}
	registry, err := repos.Load(repos.DefaultPath())
	if err != nil {
		return nil, err
	}
	initiatives := slices.DeleteFunc(listed, func(i api.Initiative) bool {
		return slices.Contains(api.InitiativeStatusesClosed, i.Status)
	})
	initiativeChoices := make([]string, 0, len(initiatives))
	for _, initiative := range initiatives {
		initiativeChoices = append(initiativeChoices, initiativeChoice(initiative))
	}
	slugs := make([]string, 0, len(vocabulary.Labels))
	for _, label := range vocabulary.Labels {
		slugs = append(slugs, label.Slug)
	}
	tags := make([]string, 0, len(vocabulary.Tags))
	for _, tag := range vocabulary.Tags {
		tags = append(tags, tag.Name)
	}
	return []prompt.Field{
		{Key: "title", Label: "Title"},
		{
			Key:      "type",
			Label:    "Type",
			Hint:     "A decision waits on a person, so the agent queue leaves it out.",
			Default:  "task",
			Choices:  api.IssueTypes,
			Validate: prompt.OneOf(api.IssueTypes),
		},
		{
			Key:      "repo",
			Label:    "Repo",
			Hint:     "The repo this is work on. Leave it empty for work on no repo.",
			Choices:  registry.Names(),
			Optional: true,
			Validate: repoName(registry),
		},
		{
			Key:      "initiative",
			Label:    "Initiative",
			Hint:     "The outcome this ships toward, by number or name. Most issues have none.",
			Choices:  initiativeChoices,
			Optional: true,
			Validate: initiativeRef(initiatives),
		},
		{
			Key:      "label",
			Label:    "Label",
			Choices:  slugs,
			Optional: true,
			Repeat:   true,
			Validate: vocabularyValue(slugs, "labels", root, []string{"labels", "create"}, "<label>"),
		},
		{
			Key:      "tag",
			Label:    "Tag",
			Hint:     "A category it belongs to. It also reads its initiative's.",
			Choices:  tags,
			Optional: true,
			Repeat:   true,
			Validate: vocabularyValue(tags, "tags", root, []string{"tags", "create"}, "<tag> --description <line>"),
		},
		{
			Key:       "description",
			Label:     "Description",
			Hint:      "What an agent could not find in the repo on its own.",
			Optional:  true,
			Multiline: true,
		},
		{
			Key:       "acceptance",
			Label:     "Acceptance",
			Hint:      "How to verify it is done.",
			Optional:  true,
			Multiline: true,
		},
	}, nil
}

// initiativeChoice is how the form offers an initiative: the number it resolves
// to, then the name, which Tab completion matches anywhere in the choice.
func initiativeChoice(initiative api.Initiative) string {
	return strconv.Itoa(initiative.Number) + " " + initiative.Name
}

// vocabularyValue accepts one of choices, as prompt.OneOf does. With no choices
// it refuses every value, saying none exist and naming the command that adds
// the first. That command is path under root, followed by args. It is named only
// where path reaches a command in root's tree, so the refusal never sends the
// reader to a command the tool lacks.
func vocabularyValue(choices []string, noun string, root *cobra.Command, path []string, args string) func(string) (string, error) {
	if len(choices) > 0 {
		return prompt.OneOf(choices)
	}
	refusal := "no " + noun + " exist yet"
	if found, rest, err := root.Find(path); err == nil && found != root && len(rest) == 0 && !found.HasSubCommands() {
		refusal += "; add one with " + found.CommandPath() + " " + args
	}
	return func(string) (string, error) { return "", errors.New(refusal) }
}

// initiativeRef accepts an initiative as N, #N, a UUID, a name or an offered
// choice. A number or a UUID passes straight through for the API to resolve,
// because the choices hold only the initiatives that take issues.
func initiativeRef(initiatives []api.Initiative) func(string) (string, error) {
	choices := make([]string, 0, len(initiatives))
	for _, initiative := range initiatives {
		choices = append(choices, initiativeChoice(initiative))
	}
	byChoice := prompt.OneOf(choices)
	return func(answer string) (string, error) {
		if isItemNumber(strings.TrimPrefix(answer, "#")) || looksLikeUUID(answer) {
			return answer, nil
		}
		for _, initiative := range initiatives {
			if strings.EqualFold(answer, initiative.Name) {
				return initiative.Name, nil
			}
		}
		chosen, err := byChoice(answer)
		if err != nil {
			return "", err
		}
		number, _, _ := strings.Cut(chosen, " ")
		return number, nil
	}
}

// isItemNumber reports whether s is a bare item number, the digits alone.
func isItemNumber(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

// parseDay refuses anything but a YYYY-MM-DD day, before the API sees it.
func parseDay(flag, value string) error {
	if _, err := time.Parse(dayLayout, value); err != nil {
		return goclikit.UsageError(fmt.Errorf("--%s %q: a day is YYYY-MM-DD", flag, value))
	}
	return nil
}

func newIssuesCreateCommand() *cobra.Command {
	var (
		asJSON         bool
		issueStatus    string
		parent         string
		discoveredFrom string
		session        string
		dependsOn      []string
		paths          []string
		refs           []string
		pursuits       []string
		deferredUntil  string
		waitsOnEvent   string
		autofix        bool
		pinFor         string
		pinVia         string
		hold           bool
		holdStep       string
	)
	cmd := &cobra.Command{
		Use:   "create --title <title> [flags]",
		Short: "File an issue",
		Long: "--title is required. --type is one of\n" +
			strings.Join(api.IssueTypes, ", ") + " (default task). The placed score orders\n" +
			"the work, and a pin puts it first.\n" +
			"--status is " + strings.Join(createStatuses, " or ") + " (default open). --repo takes a registry name, and\n" +
			"--initiative a number, name or id. --pursuit places an issue in no initiative\n" +
			"in a pursuit; one in an initiative reads its initiative's, so the two are refused\n" +
			"together.\n" +
			"\n" +
			"Pass every field as a flag to file in one shot. Leave --title out at a\n" +
			"terminal and the rest are asked for one at a time. Tab lists the choices for\n" +
			"a field that has them. Label and Tag repeat until an empty answer, and\n" +
			"Description and Acceptance take lines until a blank one. Ctrl-C abandons the\n" +
			"issue.\n" +
			"\n" +
			"--status incoming holds it out of the queue until someone accepts it, so no\n" +
			"agent takes it first. Anything a hook or a script files belongs there.\n" +
			"\n" +
			"An issue in no initiative and under no parent names its autofix choice, because\n" +
			"the filer holds the context. --autofix opens it to an unattended fix where one\n" +
			"small commit per repo carries the whole issue, something written decides the\n" +
			"change, a test or command shows it holds, and nothing needs a person.\n" +
			"--autofix=false keeps it for a session. In an initiative or under a parent it\n" +
			"may be left out, and the issue starts off.\n" +
			"\n" +
			"--path names a file or directory the issue changes, relative to its repo's\n" +
			"root, and a directory covers everything under it. Holding a claim on it warns\n" +
			"about each held issue on the same repo whose paths meet its own.\n" +
			"\n" +
			"--repo repeats, one for each repo the change reaches. With two or more, each\n" +
			"--path names its repo as <repo>:<path>, and a bare path is refused because it\n" +
			"names none of them.\n" +
			"\n" +
			"A bug's title states the fault as it shows, because its fix is not known yet.\n" +
			"Any other type's title names the change to make. A decision's names what it\n" +
			"settles. A title reading like an open record's files anyway, with a warning\n" +
			"naming it.\n" +
			"\n" +
			"--ref names a key or URL that the issue came from, such as an inbox row's\n" +
			"capture/<id>, and `issues list --ref` finds it by its prefix.\n" +
			"\n" +
			"--pin-for and --pin-via file the issue pinned ahead of every score, for a\n" +
			"person who already chose it first. --pin-for names that person, and --pin-via\n" +
			"the ref that carried their choice, such as a capture/<id> they marked now.\n" +
			"Only a service holding slate.pins.carry sends them. A person pins with\n" +
			"`issues pin`, which signs the pin as them.\n" +
			"\n" +
			"--hold claims the new issue for who is running slate, as `slate claims hold`\n" +
			"does, and prints the claim under the line naming the issue. --step names the\n" +
			"step its worklog performs. A refused hold exits nonzero and leaves the issue\n" +
			"filed. With --json the claim line goes to stderr.\n" +
			"\n" +
			"The prompt asks only for the title, type, repo, initiative, labels,\n" +
			"tags, description and acceptance. Every other flag is given on the command\n" +
			"line. A new issue that depends on its own parent is refused, since neither\n" +
			"could ever start.",
		Example: "  slate issues create\n" +
			"  slate issues create --title \"Routing drops /issues\" --type bug --repo webapp\n" +
			"  slate issues create --title \"Pick a rank scheme\" --type decision --label experiment\n" +
			"  slate issues create --title \"TestSync fails one CI run in five\" --type bug --status incoming --discovered-from 412 --description-file log.md\n" +
			"  slate issues create --title \"Capture keeps the focused pane\" --status incoming --ref capture/01a1b689-a5d6-7852-b675-6acbd13ece24\n" +
			"  slate issues create --title \"Undo drops the last edit\" --status incoming --pin-for chris --pin-via capture/01a1b689-a5d6-7852-b675-6acbd13ece24\n" +
			"  slate issues create --title \"Retry the upload once\" --repo webapp --hold --step build\n" +
			"  slate issues create --title \"Serve the schema to the web client\" --repo api --repo webapp --path api:src/schema.py --path webapp:src/schema.ts",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead, scopeRecordsPlan, scopePinsCarry, scopeClaimsHold),
		RunE: func(cmd *cobra.Command, _ []string) error {
			f := cmd.Flags()
			answers := flagAnswers(cmd, "title", "type", "repo", "initiative", "label", "tag", "description", "acceptance")
			missing := missingFlags(answers, "title")
			used := func(key string) bool { return len(missing) > 0 || answers.Has(key) }
			readsWorklog := strings.TrimSpace(session) != "" && !f.Changed("discovered-from")
			grant := []string{scopeRecordsPlan}
			if strings.TrimSpace(pinFor) != "" {
				grant = []string{scopePinsCarry}
			}
			if readsWorklog || used("initiative") || used("label") || used("tag") || slices.ContainsFunc(pursuits, namesPursuitByName) {
				grant = append(grant, scopeRecordsRead)
			}
			if hold {
				grant = append(grant, scopeClaimsHold)
			}
			narrowGrant(cmd, grant...)
			if holdStep != "" && !hold {
				return goclikit.UsageError(errors.New("--step names the step of the claim --hold takes; pass --hold too"))
			}
			if err := validStep(holdStep); err != nil {
				return err
			}
			var lease api.ClaimLease
			if hold {
				var err error
				if lease, err = claimLease(cmd, actorIdentity(), defaultClaimMinutes); err != nil {
					return err
				}
				lease.Step = nonEmpty(holdStep)
			}
			if f.Changed("status") && !slices.Contains(createStatuses, issueStatus) {
				return goclikit.UsageError(fmt.Errorf("--status %q: a new issue starts %s", issueStatus, strings.Join(createStatuses, " or ")))
			}
			if f.Changed("deferred-until") {
				if err := parseDay("deferred-until", deferredUntil); err != nil {
					return err
				}
			}
			if err := refuseBlankRef(refs); err != nil {
				return err
			}
			if err := refuseHalfAPin(pinFor, pinVia); err != nil {
				return err
			}
			if joins, _ := f.GetString("initiative"); len(pursuits) > 0 && strings.TrimSpace(joins) != "" {
				return goclikit.UsageError(errors.New("--pursuit places an issue in no initiative; an issue in --initiative reads its initiative's pursuits, so pass one or the other"))
			}
			if len(missing) > 0 && !interactive(cmd) {
				return goclikit.UsageError(fmt.Errorf("%s required — pass it, or run from a terminal to be asked", strings.Join(missing, " and ")))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			fields, err := issueCreateFields(cmd.Context(), client, cmd.Root(), used)
			if err != nil {
				return handleAPIError(err)
			}
			if err := validateAnswers(answers, fields); err != nil {
				return goclikit.UsageError(err)
			}
			if len(missing) > 0 {
				asked, err := runForm(cmd, prompt.Form{
					Intro:  "Filing an issue. Ctrl-C to abandon it.",
					Fields: unanswered(fields, answers),
				})
				if errors.Is(err, errAborted) {
					_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "\nAborted.")
					return nil
				}
				if err != nil {
					return err
				}
				answers.Merge(asked)
			}
			footprint, err := declaredFootprint(answers.All("repo"), paths)
			if err != nil {
				return err
			}
			in := api.IssueCreateInput{
				Title: answers.Get("title"), Labels: answers.All("label"), Tags: answers.All("tag"), DependsOn: dependsOn,
				Footprint: footprint, Refs: refs,
			}
			optional := map[string]**string{
				"type": &in.Type, "initiative": &in.Initiative,
				"description": &in.Description, "acceptance": &in.Acceptance,
			}
			for key, target := range optional {
				if answers.Has(key) {
					*target = ptr(answers.Get(key))
				}
			}
			in.Status = valuedStrFlag(f, "status", &issueStatus)
			in.Parent = valuedStrFlag(f, "parent", &parent)
			in.DiscoveredFrom = valuedStrFlag(f, "discovered-from", &discoveredFrom)
			if readsWorklog {
				if in.DiscoveredFrom, err = sessionIssue(cmd.Context(), client, session); err != nil {
					return handleArgumentAPIError(err)
				}
			}
			in.DeferredUntilDate = valuedStrFlag(f, "deferred-until", &deferredUntil)
			in.WaitsOnEvent = valuedStrFlag(f, "waits-on-event", &waitsOnEvent)
			if f.Changed("autofix") {
				in.Autofix = &autofix
			}
			if in.Pursuits, err = pursuitNumbers(cmd, client, pursuits); err != nil {
				return err
			}
			if strings.TrimSpace(pinFor) != "" {
				in.PinFor, in.PinVia = &pinFor, &pinVia
			}

			if asJSON {
				body, err := askForResource(cmd, func(ctx context.Context) error {
					_, err := client.CreateIssue(ctx, in, issueZone())
					return err
				})
				if err != nil {
					return handleArgumentAPIError(err)
				}
				filed, err := readWritten(body)
				if err != nil {
					return err
				}
				if err := printWritten(cmd, body, filed); err != nil {
					return err
				}
				if !hold {
					return nil
				}
				// stdout carries the issue's resource alone, so the claim line goes to stderr.
				return holdFiled(cmd, client, filed.number(), lease, cmd.ErrOrStderr())
			}
			written, err := client.CreateIssue(cmd.Context(), in, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			issue := written.Issue
			summary := fmt.Sprintf("Filed #%d %s (%s)", issue.Number, issue.Title, issue.Status)
			if issue.DiscoveredFrom != nil {
				summary += fmt.Sprintf(", found in #%d", issue.DiscoveredFrom.Number)
			}
			if err := reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), summary); err != nil {
				return err
			}
			if hold {
				if err := holdFiled(cmd, client, issue.Number, lease, cmd.OutOrStdout()); err != nil {
					return err
				}
			}
			if err := honoredTagWrite(&in.Tags, issue.Number, issue.Tags); err != nil {
				return err
			}
			if err := honoredIssuePursuitWrite(&in.Pursuits, issue); err != nil {
				return err
			}
			return honoredRefWrite(refs, issue.Number, issue.Refs)
		},
	}
	f := cmd.Flags()
	f.String("title", "", "Issue title (asked for when omitted)")
	f.String("type", "", "One of: "+strings.Join(api.IssueTypes, ", ")+" (default task)")
	withFlagValues(cmd, "type", api.IssueTypes...)
	f.StringArray("repo", nil, footprintRepoHelp+"; omit for work on no repo")
	f.String("initiative", "", "Initiative this ships toward, by number, name or id")
	f.StringArray("label", nil, "Label to carry (repeatable; see: slate labels list)")
	f.StringArray("tag", nil, tagSetHelp)
	f.StringArrayVar(&pursuits, "pursuit", nil, pursuitSetHelp+"; only for an issue in no initiative")
	f.String("description", "", "What an agent could not find in the repo on its own")
	f.String("acceptance", "", "How to verify it is done")
	f.StringVar(&issueStatus, "status", "", "Where it starts: "+strings.Join(createStatuses, " or ")+" (default open)")
	withFlagValues(cmd, "status", createStatuses...)
	f.StringVar(&parent, "parent", "", "Parent issue, which waits on this one")
	f.StringVar(&discoveredFrom, "discovered-from", "", "Issue whose work turned this up (default: the issue --session's worklog is on; empty sets none)")
	addActingSessionFlag(f, &session, agentSessionHelp+", whose worklog's issue --discovered-from defaults to")
	f.StringArrayVar(&dependsOn, "depends-on", nil, "Issue this waits on (repeatable)")
	f.StringArrayVar(&paths, "path", nil, footprintPathHelp)
	f.StringArrayVar(&refs, "ref", nil, refSetHelp)
	f.StringVar(&deferredUntil, "deferred-until", "", "Day before which it is not ready, as YYYY-MM-DD")
	f.StringVar(&waitsOnEvent, "waits-on-event", "", waitsOnEventHelp)
	f.BoolVar(&autofix, "autofix", false, autofixSetHelp)
	f.StringVar(&pinFor, "pin-for", "", "Person whose pin the filing carries, under slate.pins.carry alone (needs --pin-via)")
	f.StringVar(&pinVia, "pin-via", "", "Ref that carried the person's pin, such as capture/<id> (needs --pin-for)")
	f.BoolVar(&hold, "hold", false, "Claim the new issue, as slate claims hold does")
	addStepFlag(cmd, &holdStep, "The step the --hold claim's worklog performs")
	f.BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// holdFiled holds a claim on the issue create just filed and prints the claim
// line to out. A refused hold names the number, because the issue stays filed
// and the caller holds it again by that number.
func holdFiled(cmd *cobra.Command, client *api.Client, number int, lease api.ClaimLease, out io.Writer) error {
	written, err := client.HoldClaim(cmd.Context(), strconv.Itoa(number), lease, issueZone())
	if err != nil {
		return fmt.Errorf("#%d is filed, but holding it failed: %w", number, handleArgumentAPIError(err))
	}
	effects := api.Effects(written.SideEffects, written.Warnings)
	for _, warning := range effects.Warnings {
		_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Warning: "+warning.Message)
	}
	if summary := claimSummary("Holding", written.Claim, time.Now()); summary != "" {
		_, _ = fmt.Fprintln(out, summary)
	}
	for _, effect := range effects.SideEffects {
		_, _ = fmt.Fprintln(out, "  "+effect.Message)
	}
	return nil
}

// refuseHalfAPin refuses a pin missing its person or the ref that carried it.
func refuseHalfAPin(pinFor, pinVia string) error {
	if (strings.TrimSpace(pinFor) == "") != (strings.TrimSpace(pinVia) == "") {
		return goclikit.UsageError(errors.New("--pin-for and --pin-via go together: the person whose pin it is, and the ref that carried it"))
	}
	return nil
}

// sessionIssue is the issue the session's live worklog is on, as a reference
// --discovered-from takes. It is nil for no session, no live worklog, or a
// worklog on an initiative or idea.
func sessionIssue(ctx context.Context, client *api.Client, session string) (*string, error) {
	if strings.TrimSpace(session) == "" {
		return nil, nil
	}
	worklog, err := client.CurrentWorklog(ctx, session)
	if err != nil || worklog == nil || worklog.Record.Kind != api.RecordKindIssue {
		return nil, err
	}
	return ptr(strconv.Itoa(worklog.RecordNumber)), nil
}

// --- Edit ---

// issueClearableFlags maps each edit flag an empty value clears to the field it
// empties. --label, --tag and --path are left out, because each empties to []
// rather than null. So is --repo, which empties the footprint.
var issueClearableFlags = map[string]string{
	"description": "description", "acceptance": "acceptance",
	"initiative": "initiative", "parent": "parent", "discovered-from": "discovered_from",
	"deferred-until": "deferred_until_date", "waits-on-event": "waits_on_event",
}

// issueRequiredFlags are the fields every issue carries, so none can be emptied.
var issueRequiredFlags = []string{"title", "type"}

// editMistakenFor are the verbs other trackers name their field write with, so
// every noun's edit is suggested when one of them is typed in its place.
var editMistakenFor = []string{"update", "change", "modify", "set"}

// waitsOnEventHelp is the help an issue write's --waits-on-event carries.
const waitsOnEventHelp = "Outside event, in words, that it is not ready before"

// autofixSetHelp is the help an issue write's --autofix carries.
const autofixSetHelp = "True opens it to an unattended fix, unless its initiative or a parent is off; false keeps it and its children from one"

type issueEditFlags struct {
	title, description, acceptance                    string
	issueType                                         string
	initiative, parent, discoveredFrom, deferredUntil string
	waitsOnEvent                                      string
	repos, labels, tags, paths, pursuits              []string
	autofix                                           bool
	benefit                                           benefitFlags
	// judging is set once the benefit flags read as a judgment, so a run judging alone has something to change.
	judging bool
	// footprint is what --repo and --path ask of the footprint, which runIssueUpdate settles against the issue.
	footprint *footprintEdit
}

func newIssuesEditCommand() *cobra.Command {
	var (
		v      issueEditFlags
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "edit <issue> [flags]",
		Short: "Change an issue's fields",
		Long: "Update only the fields whose flags you pass. Status moves through the\n" +
			"lifecycle verbs instead: accept, complete, cancel and reopen.\n" +
			"\n" +
			"An empty value empties the field: --repo \"\" takes it off every repo and\n" +
			"--deferred-until \"\" makes it ready today. --waits-on-event names an outside\n" +
			"event that the work cannot start before, and keeps the issue out of `slate\n" +
			"next` until --waits-on-event \"\" says the event happened. --label replaces the whole set,\n" +
			"and --label \"\" removes every label. --tag, --path and --pursuit do the same\n" +
			"for its tags, the paths it changes and its pursuits. Its initiative's tags stay\n" +
			"on it either way. --pursuit is refused on an issue in an initiative, which\n" +
			"reads its initiative's pursuits, and joining one drops the issue's own.\n" +
			"\n" +
			"--repo repeats, one for each repo the change reaches, and replaces the set:\n" +
			"a repo it keeps keeps its paths, and a repo it leaves out leaves the footprint,\n" +
			"a commit's included. On an issue reaching two or more repos, --path names its\n" +
			"repo as <repo>:<path>, and a bare path is refused because it names none.\n" +
			"--title and --type cannot be emptied.\n" +
			"--autofix=false keeps it and its children from an unattended fix.\n" +
			"\n" +
			benefitHelpLong + "\n" +
			"\n" +
			"A service's grant asks for slate.records.recheck where the edit changes only\n" +
			"the title or description, for slate.records.plan for any other field, and for\n" +
			"slate.records.judge for a benefit.",
		Example: "  slate issues edit 412 --autofix=false\n" +
			"  slate issues edit 412 --description-file description.md\n" +
			"  slate issues edit 412 --acceptance-file acceptance.md\n" +
			"  slate issues edit 412 --label agent-friction --tag security\n" +
			"  slate issues edit 412 --path cli/internal/cli --path docs/issues.md\n" +
			"  slate issues edit 412 --repo slate --repo fleet --path slate:cli/internal/cli --path fleet:cmd/fleet\n" +
			"  slate issues edit 412 --pursuit 2984\n" +
			"  slate issues edit 412 --initiative \"\" --deferred-until 2026-11-01\n" +
			"  slate issues edit 412 --benefit-per-week 2000000 --benefit-reason \"Every sync after it starts clean\"",
		SuggestFor:  editMistakenFor,
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan, scopeRecordsRecheck, scopeRecordsJudge, scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			judgment, err := v.benefit.judgment(cmd)
			if err != nil {
				return err
			}
			v.judging = judgment != nil
			in, clear, err := v.update(cmd)
			if err != nil {
				return err
			}
			switch edits := in != (api.IssueUpdateInput{}) || len(clear) > 0 || v.footprint != nil; {
			case !edits:
				narrowGrant(cmd, judgmentGrant...)
				return runJudgment(cmd, *judgment, asJSON, func(_ context.Context, client *api.Client) (int, error) {
					issue, err := readIssueResource(cmd, client, args[0], "metadata.identifiers")
					return recordNumber(issue.Metadata), err
				})
			case judgment != nil:
				narrowGrant(cmd, append(v.grant(in, clear), scopeRecordsJudge)...)
			default:
				narrowGrant(cmd, v.grant(in, clear)...)
			}
			return runIssueUpdate(cmd, args[0], in, clear, v.pursuitsToNumber(cmd), asJSON, "Updated", judgment, v.footprint)
		},
	}
	v.register(cmd)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func (v *issueEditFlags) register(cmd *cobra.Command) {
	f := cmd.Flags()
	f.StringVar(&v.title, "title", "", "New title")
	f.StringVar(&v.description, "description", "", "New description (empty clears)")
	f.StringVar(&v.acceptance, "acceptance", "", "New acceptance (empty clears)")
	f.StringArrayVar(&v.repos, "repo", nil, footprintRepoHelp+"; replaces the set, empty takes it off every repo")
	f.StringVar(&v.issueType, "type", "", "One of: "+strings.Join(api.IssueTypes, ", "))
	withFlagValues(cmd, "type", api.IssueTypes...)
	f.StringVar(&v.initiative, "initiative", "", "Initiative by number, name or id (empty removes it)")
	f.StringVar(&v.parent, "parent", "", "Parent issue (empty removes it)")
	f.StringVar(&v.discoveredFrom, "discovered-from", "", "Issue whose work turned this up (empty removes it)")
	f.StringVar(&v.deferredUntil, "deferred-until", "", "Day before which it is not ready, as YYYY-MM-DD (empty clears)")
	f.StringVar(&v.waitsOnEvent, "waits-on-event", "", waitsOnEventHelp+" (empty says it happened)")
	f.StringArrayVar(&v.labels, "label", nil, "Label (repeatable; replaces the set, empty removes every label)")
	f.StringArrayVar(&v.tags, "tag", nil, tagReplaceHelp)
	f.StringArrayVar(&v.paths, "path", nil, footprintPathHelp+"; replaces the set, empty removes every path")
	f.StringArrayVar(&v.pursuits, "pursuit", nil, pursuitReplaceHelp+"; only for an issue in no initiative")
	f.BoolVar(&v.autofix, "autofix", false, autofixSetHelp)
	v.benefit.register(cmd)
}

// update settles every refusal that needs no server state, then builds the body
// and the list of fields to send as null.
func (v *issueEditFlags) update(cmd *cobra.Command) (api.IssueUpdateInput, []string, error) {
	f := cmd.Flags()
	for _, name := range issueRequiredFlags {
		if readFlagIntent(f, name) == flagClears {
			return api.IssueUpdateInput{}, nil, goclikit.UsageError(fmt.Errorf("--%s cannot be emptied — every issue carries one", name))
		}
	}
	for _, name := range []string{"repo", "label", "path", "pursuit"} {
		if readFlagIntent(f, name) == flagMixesEmptyWithValues {
			return api.IssueUpdateInput{}, nil, goclikit.UsageError(fmt.Errorf("--%s given both a value and an empty one — an empty value removes every %s, so pass one or the other", name, name))
		}
	}
	if err := validateIssueType(f, "type", v.issueType); err != nil {
		return api.IssueUpdateInput{}, nil, err
	}
	for _, repo := range v.repos {
		if err := validateRepoFlag(cmd, repo); err != nil {
			return api.IssueUpdateInput{}, nil, err
		}
	}
	if readFlagIntent(f, "deferred-until") == flagCarriesValues {
		if err := parseDay("deferred-until", v.deferredUntil); err != nil {
			return api.IssueUpdateInput{}, nil, err
		}
	}
	in := api.IssueUpdateInput{
		Title:             valuedStrFlag(f, "title", &v.title),
		Description:       valuedStrFlag(f, "description", &v.description),
		Acceptance:        valuedStrFlag(f, "acceptance", &v.acceptance),
		Type:              valuedStrFlag(f, "type", &v.issueType),
		Initiative:        valuedStrFlag(f, "initiative", &v.initiative),
		Parent:            valuedStrFlag(f, "parent", &v.parent),
		DiscoveredFrom:    valuedStrFlag(f, "discovered-from", &v.discoveredFrom),
		DeferredUntilDate: valuedStrFlag(f, "deferred-until", &v.deferredUntil),
		WaitsOnEvent:      valuedStrFlag(f, "waits-on-event", &v.waitsOnEvent),
	}
	if f.Changed("autofix") {
		in.Autofix = &v.autofix
	}
	switch readFlagIntent(f, "label") {
	case flagClears:
		in.Labels = &[]string{}
	case flagCarriesValues:
		in.Labels = &v.labels
	case flagUntouched, flagMixesEmptyWithValues:
	}
	if f.Changed("repo") || f.Changed("path") {
		v.footprint = &footprintEdit{
			repos: distinctRepos(v.repos), setRepos: f.Changed("repo"),
			paths: slices.DeleteFunc(slices.Clone(v.paths), func(path string) bool { return strings.TrimSpace(path) == "" }), setPaths: f.Changed("path"),
		}
	}
	tags, err := tagsEdited(f, v.tags)
	if err != nil {
		return api.IssueUpdateInput{}, nil, err
	}
	in.Tags = tags
	if f.Changed("pursuit") {
		// Empty here, and numbered by runIssueUpdate once its client can resolve a name.
		in.Pursuits = &[]int{}
	}

	var clear []string
	for name, field := range issueClearableFlags {
		if readFlagIntent(f, name) == flagClears {
			clear = append(clear, field)
		}
	}
	sort.Strings(clear)
	if in == (api.IssueUpdateInput{}) && len(clear) == 0 && !v.judging && v.footprint == nil {
		return api.IssueUpdateInput{}, nil, goclikit.UsageError(errors.New("nothing to change — pass at least one field flag"))
	}
	return in, clear, nil
}

// pursuitsToNumber is each --pursuit an edit passed with a value, which
// runIssueUpdate turns into numbers, and nil where it passed none or cleared them.
func (v *issueEditFlags) pursuitsToNumber(cmd *cobra.Command) []string {
	if readFlagIntent(cmd.Flags(), "pursuit") != flagCarriesValues {
		return nil
	}
	return v.pursuits
}

// grant is editGrant, and the read of the issue's footprint that a --repo or
// --path settles against.
func (v *issueEditFlags) grant(in api.IssueUpdateInput, clear []string) []string {
	if v.footprint == nil {
		return editGrant(in, clear)
	}
	return append(editGrant(in, clear), scopeRecordsRead)
}

// editGrant is the scopes an edit's body passes under for a service:
// recheck for a title or description alone, plan for anything else, and both
// where either rides beside another field, which no one scope admits.
func editGrant(in api.IssueUpdateInput, clear []string) []string {
	rewords := in.Title != nil || in.Description != nil || slices.Contains(clear, "description")
	in.Title, in.Description = nil, nil
	rest := in != (api.IssueUpdateInput{}) || slices.ContainsFunc(clear, func(field string) bool { return field != "description" })
	switch {
	case !rewords:
		return []string{scopeRecordsPlan}
	case rest:
		return []string{scopeRecordsPlan, scopeRecordsRecheck}
	}
	return []string{scopeRecordsRecheck}
}

// runIssueUpdate applies a PATCH, then the benefit judgment where the edit
// carried one, and reports the issue it left. A footprint edit is settled
// against the issue's footprint as it stands first.
func runIssueUpdate(cmd *cobra.Command, ref string, in api.IssueUpdateInput, clear, pursuits []string, asJSON bool, verb string, judgment *api.BenefitJudgment, footprint *footprintEdit) error {
	client, err := newAPIClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	if footprint != nil {
		issue, err := readIssueResource(cmd, client, ref, "spec.footprint")
		if err != nil {
			return handleArgumentAPIError(err)
		}
		registry, err := repos.Load(repos.DefaultPath())
		if err != nil {
			return err
		}
		if err := footprint.apply(issue.Spec.Footprint, registry, &in); err != nil {
			return err
		}
	}
	if pursuits != nil {
		numbers, err := pursuitNumbers(cmd, client, pursuits)
		if err != nil {
			return err
		}
		in.Pursuits = &numbers
	}
	if asJSON {
		return printEditedWrite(cmd, client, judgment, func(ctx context.Context) error {
			_, err := client.UpdateIssue(ctx, ref, in, clear, issueZone())
			return err
		})
	}
	written, err := cutResource[api.IssueResourceWritten](cmd, editedIssueFields, func(ctx context.Context) error {
		_, err := client.UpdateIssue(ctx, ref, in, clear, issueZone())
		return err
	})
	if err != nil {
		return handleArgumentAPIError(err)
	}
	issue, number := written.Resource, recordNumber(written.Resource.Metadata)
	judged, judgeErr := judgeAfter(cmd, client, number, judgment)
	summary := fmt.Sprintf("%s #%d %s (%s)", verb, number, issue.Spec.Title, issue.Status.State)
	if err := reportEdit(cmd, written, api.Effects(written.SideEffects, written.Warnings), summary, judged); err != nil {
		return err
	}
	if judgeErr != nil {
		return judgeErr
	}
	if err := honoredTagWrite(in.Tags, number, issue.Spec.Tags); err != nil {
		return err
	}
	if issue.Spec.Initiative != nil {
		return nil
	}
	return honoredPursuitWrite(in.Pursuits, number, issue.Status.Pursuits)
}

func newIssuesDeleteCommand() *cobra.Command {
	var (
		yes    bool
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "delete <issue> [--yes]",
		Short: "Delete an issue, its comments, its edges and its claims",
		Long: "For an issue filed by mistake. Work that will not be done is canceled\n" +
			"instead, which keeps the reason. Every claim it has had goes with it, live or\n" +
			"ended, with a warning when another holder's live claim was one. Its children,\n" +
			"the issues found during its work and the issues canceled as its duplicates\n" +
			"stay, with the link to it removed. It prints each claim it took, each child\n" +
			"left with no parent and each issue that stops depending on it. Prompts\n" +
			"unless --yes.",
		Example:     "  slate issues delete 412 --yes",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if !yes {
				issue, err := readIssueResource(cmd, client, args[0], "spec.title")
				if err != nil {
					return handleArgumentAPIError(err)
				}
				if number := recordNumber(issue.Metadata); !answeredAnother(args[0], number) {
					ok, err := confirm(cmd, fmt.Sprintf("Delete #%d %q? This cannot be undone.", number, issue.Spec.Title))
					if err != nil {
						return err
					}
					if !ok {
						_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Aborted.")
						return nil
					}
				}
			}
			deleted, err := client.DeleteIssue(cmd.Context(), args[0], issueZone())
			if err != nil {
				return handleAPIError(err)
			}
			return reportWrite(cmd, asJSON, deleted, api.Effects(deleted.SideEffects, deleted.Warnings), fmt.Sprintf("Deleted #%d %s", deleted.Deleted.Number, deleted.Deleted.Title))
		},
	}
	cmd.Flags().BoolVarP(&yes, "yes", "y", false, "Skip the confirmation prompt")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

// --- Lifecycle ---

// runIssueTransition moves an issue between statuses after checking it is in
// one the verb is for. The read and the write are two requests, so this guards
// against the wrong verb rather than against a concurrent edit.
func runIssueTransition(cmd *cobra.Command, ref string, from []string, in api.IssueUpdateInput, asJSON bool, verb string) error {
	client, err := newAPIClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	current, err := readIssueResource(cmd, client, ref, "status.state")
	if err != nil {
		return handleArgumentAPIError(err)
	}
	if state := current.Status.State; !slices.Contains(from, state) {
		return fmt.Errorf("#%d is %s — %s applies to an issue that is %s",
			recordNumber(current.Metadata), state, cmd.Name(), strings.Join(from, " or "))
	}
	if asJSON {
		return printWrittenResource(cmd, func(ctx context.Context) error {
			_, err := client.UpdateIssue(ctx, ref, in, nil, issueZone())
			return err
		})
	}
	written, err := cutResource[api.IssueResourceWritten](cmd, issueLineFields, func(ctx context.Context) error {
		_, err := client.UpdateIssue(ctx, ref, in, nil, issueZone())
		return err
	})
	if err != nil {
		return handleArgumentAPIError(err)
	}
	issue := written.Resource
	summary := fmt.Sprintf("%s #%d %s (%s)", verb, recordNumber(issue.Metadata), issue.Spec.Title, issue.Status.State)
	return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), summary)
}

func newIssuesAcceptCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "accept <issue>",
		Short:       "Move an incoming issue into the queue",
		Long:        "Incoming holds what a hook or a script filed until someone accepts it as real work.",
		Example:     "  slate issues accept 412",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead, scopeRecordsRecheck),
		RunE: func(cmd *cobra.Command, args []string) error {
			open := api.IssueStatusOpen
			return runIssueTransition(cmd, args[0], []string{api.IssueStatusIncoming}, api.IssueUpdateInput{Status: &open}, asJSON, "Accepted")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// closedByHelp is the flag's usage line on every verb that closes an issue.
const closedByHelp = "Who is closing it (empty records the signed-in user)"

// closer is the actor a close sends. The default names whoever runs slate, so it
// is sent unless emptied, and an empty one leaves the server to record the
// signed-in user.
func closer(cmd *cobra.Command, closedBy *string) *string {
	if readFlagIntent(cmd.Flags(), "closed-by") == flagClears {
		return nil
	}
	return closedBy
}

func newIssuesCompleteCommand() *cobra.Command {
	var (
		closedBy string
		asJSON   bool
	)
	cmd := &cobra.Command{
		Use:   "complete <issue>",
		Short: "Mark an issue done",
		Long: "Records when it closed and who closed it, and ends its claim as completed,\n" +
			"printing whose claim it ended. A parent is refused while a child is still\n" +
			"open. Say what shipped with `slate comments add`, so the thread holds it.\n" +
			"--closed-by defaults to who is running slate: the Claude Code session, the worker\n" +
			"$" + actorWorkerEnv + " names, or user@host.",
		Example:     "  slate issues complete 412",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead, scopeIssuesClose),
		RunE: func(cmd *cobra.Command, args []string) error {
			completed := api.IssueStatusCompleted
			in := api.IssueUpdateInput{Status: &completed, ClosedBy: closer(cmd, &closedBy)}
			return runIssueTransition(cmd, args[0], unclosedStatuses, in, asJSON, "Completed")
		},
	}
	cmd.Flags().StringVar(&closedBy, "closed-by", actorIdentity(), closedByHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newIssuesCancelCommand() *cobra.Command {
	var (
		reason      string
		duplicateOf string
		closedBy    string
		asJSON      bool
	)
	cmd := &cobra.Command{
		Use:   "cancel <issue> --reason <why> | --duplicate-of <issue>",
		Short: "Close an issue that will not be done",
		Long: "Canceling needs a reason, the issue this one duplicates, or both. A bare\n" +
			"cancel invites the same issue back next month. It ends the issue's claim as\n" +
			"canceled, printing whose. --closed-by defaults to who is running slate, as it\n" +
			"does for complete.",
		Example: "  slate issues cancel 412 --reason \"the router rewrite removed the path\"\n" +
			"  slate issues cancel 413 --duplicate-of 412",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead, scopeRecordsRecheck),
		RunE: func(cmd *cobra.Command, args []string) error {
			in := api.IssueUpdateInput{
				StatusReason: valuedStrFlag(cmd.Flags(), "reason", &reason),
				DuplicateOf:  valuedStrFlag(cmd.Flags(), "duplicate-of", &duplicateOf),
				ClosedBy:     closer(cmd, &closedBy),
			}
			if in.StatusReason == nil && in.DuplicateOf == nil {
				return goclikit.UsageError(errors.New("--reason or --duplicate-of is required — say why it will not be done"))
			}
			canceled := api.IssueStatusCanceled
			in.Status = &canceled
			return runIssueTransition(cmd, args[0], unclosedStatuses, in, asJSON, "Canceled")
		},
	}
	cmd.Flags().StringVar(&reason, "reason", "", "Why it will not be done")
	cmd.Flags().StringVar(&duplicateOf, "duplicate-of", "", "The issue this one duplicates")
	cmd.Flags().StringVar(&closedBy, "closed-by", actorIdentity(), closedByHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newIssuesReopenCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "reopen <issue>",
		Short: "Return a completed or canceled issue to the queue",
		Long: "Clears when and by whom it closed, the cancel reason, and the duplicate link.\n" +
			"A completed issue holds no open work, so each completed ancestor reopens\n" +
			"with it, and each one reopened prints under the issue.",
		Example:     "  slate issues reopen 412",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			open := api.IssueStatusOpen
			return runIssueTransition(cmd, args[0], api.IssueStatusesClosed, api.IssueUpdateInput{Status: &open}, asJSON, "Reopened")
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// --- Order and dependencies ---

// newIssuesReorderCommand moves an issue beside another of its initiative's
// issues in the queue `slate next` reads.
func newIssuesReorderCommand() *cobra.Command {
	var (
		before string
		after  string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "reorder <issue> --before <issue> | --after <issue>",
		Short: "Move an issue directly before or after another of its initiative's issues",
		Long: "An initiative's issues run together in its slot, in the order their ranks\n" +
			"set, and this moves one among them. Every other slot is an idea, an\n" +
			"initiative, or an issue in no initiative, and its placed score sets its place,\n" +
			"so a move of one is refused: judging its benefit again moves it at the next\n" +
			"upkeep pass, and `pin` holds it ahead of every score. An issue sorting just\n" +
			"ahead of the work waiting on it moves with that work. A pinned issue moves only\n" +
			"among pinned ones.",
		Example:     "  slate issues reorder 412 --before 398\n  slate issues reorder 412 --after 420",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsPlan),
		RunE: func(cmd *cobra.Command, args []string) error {
			if (before == "") == (after == "") {
				return goclikit.UsageError(errors.New("pass exactly one of --before and --after"))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			move := api.RankMove{Before: before, After: after}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, _, _, err := queuePlaceWrites["issue"].rank(ctx, client, args[0], move)
					return err
				})
			}
			written, effects, moved, err := queuePlaceWrites["issue"].rank(cmd.Context(), client, args[0], move)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			where := "before " + issueRefLabel(before)
			if after != "" {
				where = "after " + issueRefLabel(after)
			}
			return reportWrite(cmd, false, written, effects, fmt.Sprintf("Moved %s %s", moved, where))
		},
	}
	cmd.Flags().StringVar(&before, "before", "", "Issue to place it directly ahead of, in the same initiative")
	cmd.Flags().StringVar(&after, "after", "", "Issue to place it directly behind, in the same initiative")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// issueRefLabel prints a reference the way issue rows print a number.
func issueRefLabel(ref string) string {
	if _, err := strconv.Atoi(ref); err == nil {
		return "#" + ref
	}
	return ref
}
