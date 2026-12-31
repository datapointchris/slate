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

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"
	"github.com/spf13/pflag"

	"github.com/datapointchris/slate/cli/internal/api"
)

// issueHints are the ways to find a valid issue number after a 404.
var issueHints = []string{
	anyRecordHint,
	searchHint,
	"Completed and canceled issues are hidden: slate issues list --status all",
}

// joinedHints is the hints of a command that reads more than one kind, each
// line once, because every kind's list opens with anyRecordHint.
func joinedHints(lists ...[]string) []string {
	var joined []string
	for _, hint := range slices.Concat(lists...) {
		if !slices.Contains(joined, hint) {
			joined = append(joined, hint)
		}
	}
	return joined
}

const (
	issueGroupRead      = "read"
	issueGroupFile      = "file"
	issueGroupLifecycle = "lifecycle"
	issueGroupOrder     = "order"
	issueGroupForest    = "forest"
)

func newIssuesCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:        "issues",
		SuggestFor: []string{"items", "item"},
		Short:      "Track development work: bugs, features, chores, and the decisions they wait on",
		Long: "Development work, mostly filed and taken by agents. An issue needs no project:\n" +
			"its repo, labels and dependencies place it, and an optional initiative groups\n" +
			"the issues that ship together.\n" +
			"\n" +
			"An issue is ready when it is open, nobody holds a live claim on it, every\n" +
			"issue it depends on through a start edge is closed, its deferral day has come,\n" +
			"none of its children is still open, and it is not shelved in a someday\n" +
			"initiative. A merge edge holds only the merge, so it leaves the issue ready. A\n" +
			"someday issue that work outside someday depends on is not shelved.\n" +
			"`slate next` lists the ready issues in the order to take them: by the score\n" +
			"an upkeep pass placed, with each initiative's issues together in its slot in\n" +
			"rank order. `issues reorder` moves an issue among its initiative's issues. An\n" +
			"issue that blocks other work sorts just ahead of the most valuable of it.\n" +
			"`slate dependencies` adds and draws what an issue waits on.\n" +
			"\n" +
			"Working an issue starts with a claim and ends with a close. Before the first\n" +
			"edit, `slate claims hold <issue>` takes it, or `slate claims hold --next`\n" +
			"takes the head of `slate next`. A change that carries several issues holds\n" +
			"each one. `complete` and `cancel` end the claim and say so. `slate claims\n" +
			"release` hands an issue back unfinished, and `slate claims list` shows every\n" +
			"claim held.\n" +
			"\n" +
			"A decision waits on a person, so `slate next` lists it at step decide and\n" +
			"`slate claims hold --next` leaves it out. An open question the work waits on\n" +
			"is a decision issue it depends on.",
		Example: "  slate issues list --repo webapp                                  the open work in one repo\n" +
			"  slate issues show 412                                            one issue, its edges and comments\n" +
			"  slate issues create --title \"Routing drops /issues\" --type bug   file a bug\n" +
			"  slate issues complete 412                                        close it once the work lands",
	})
	goclikit.WithRecoveryHints(cmd, issueHints...)
	cmd.AddGroup(
		&cobra.Group{ID: issueGroupRead, Title: "Reading:"},
		&cobra.Group{ID: issueGroupFile, Title: "Filing:"},
		&cobra.Group{ID: issueGroupLifecycle, Title: "Lifecycle:"},
		&cobra.Group{ID: issueGroupOrder, Title: "Order:"},
		&cobra.Group{ID: issueGroupForest, Title: "Carrying the change through its workforest:"},
	)
	add := func(group string, commands ...*cobra.Command) {
		for _, c := range commands {
			c.GroupID = group
			cmd.AddCommand(c)
		}
	}
	add(issueGroupRead,
		newIssuesListCommand(),
		goclikit.WithRecoveryHints(newIssuesShowCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesStepsCommand(), issueHints...),
	)
	add(issueGroupFile,
		goclikit.WithRecoveryHints(newIssuesCreateCommand(), joinedHints(issueHints, initiativeHints)...),
		goclikit.WithRecoveryHints(newIssuesEditCommand(), joinedHints(issueHints, initiativeHints)...),
		goclikit.WithRecoveryHints(newRefsLinkCommand("issue",
			"  slate issues link 412 capture/01a1b689-a5d6-7852-b675-6acbd13ece24\n"+
				"  slate issues link 412 https://example.com/thread/9 --note \"Where it came up\""), issueHints...),
		goclikit.WithRecoveryHints(newIssuesDeleteCommand(), issueHints...),
	)
	add(issueGroupLifecycle,
		goclikit.WithRecoveryHints(newIssuesAcceptCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesCompleteCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesCancelCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesReopenCommand(), issueHints...),
	)
	add(issueGroupOrder,
		goclikit.WithRecoveryHints(newIssuesReorderCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesPinCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesUnpinCommand(), issueHints...),
	)
	add(issueGroupForest,
		goclikit.WithRecoveryHints(newIssuesStartCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesDiffCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesPushCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesReviewCommand(), issueHints...),
		goclikit.WithRecoveryHints(newIssuesLandCommand(), issueHints...),
	)
	return cmd
}

// --- Filters ---

// issueFilterFlags are the questions a list of issues answers.
type issueFilterFlags struct {
	status      string
	repo        string
	paths       []string
	issueType   string
	label       string
	tag         string
	pursuit     string
	initiative  string
	parent      string
	band        string
	closedBy    string
	search      string
	ref         string
	blocked     bool
	autofixable bool
}

func (v *issueFilterFlags) register(cmd *cobra.Command) {
	f := cmd.Flags()
	f.StringVar(&v.status, "status", "", "One of: "+strings.Join(api.IssueStatuses, ", ")+" (default unclosed)")
	withFlagValues(cmd, "status", api.IssueStatuses...)
	f.StringVar(&v.repo, "repo", "", "Only issues on this repo (empty string for issues on no repo)")
	f.StringArrayVar(&v.paths, "path", nil, "Only issues whose footprint in --repo names a path meeting this file or directory, repeatable")
	f.StringVar(&v.issueType, "type", "", "One of: "+strings.Join(api.IssueTypes, ", "))
	withFlagValues(cmd, "type", api.IssueTypes...)
	f.StringVar(&v.label, "label", "", "Only issues carrying this label (see: slate labels list)")
	f.StringVar(&v.tag, "tag", "", tagFilterHelp)
	f.StringVar(&v.pursuit, "pursuit", "", "Only issues whose initiative is in this pursuit, by number or exact name (see: slate pursuits list)")
	f.StringVar(&v.initiative, "initiative", "", "Only issues in this initiative, by number, name or id")
	f.StringVar(&v.parent, "parent", "", "Only the children of this issue")
	f.StringVar(&v.band, "band", "", "Only issues whose effective score is in this band: "+strings.Join(api.Bands, ", "))
	withFlagValues(cmd, "band", api.Bands...)
	f.StringVar(&v.closedBy, "closed-by", "", "Only issues whose closer starts with this, such as claude-code/")
	f.StringVar(&v.search, "search", "", "Only issues whose title, description or acceptance holds every one of these words and double-quoted phrases, or whose number one names")
	f.StringVar(&v.ref, "ref", "", refFilterHelp)
	f.BoolVar(&v.blocked, "blocked", false, "Only issues waiting on an unclosed dependency (--blocked=false for the rest)")
	f.BoolVar(&v.autofixable, "autofixable", false, autofixableFilterHelp)
}

const autofixableFilterHelp = "Only issues whose own, initiative's and parents' autofix are all on (--autofixable=false for the rest)"

// filter validates what can be refused without the API and builds the query.
func (v *issueFilterFlags) filter(cmd *cobra.Command) (api.IssueFilter, error) {
	f := cmd.Flags()
	if f.Changed("status") && !slices.Contains(api.IssueStatuses, v.status) {
		return api.IssueFilter{}, goclikit.UsageError(fmt.Errorf("unknown status %q — one of: %s", v.status, strings.Join(api.IssueStatuses, ", ")))
	}
	if err := validateIssueType(f, "type", v.issueType); err != nil {
		return api.IssueFilter{}, err
	}
	if f.Changed("band") && !slices.Contains(api.Bands, v.band) {
		return api.IssueFilter{}, goclikit.UsageError(fmt.Errorf("unknown band %q — one of: %s", v.band, strings.Join(api.Bands, ", ")))
	}
	repo, err := repoFlagValue(cmd, v.repo)
	if err != nil {
		return api.IssueFilter{}, err
	}
	if len(v.paths) > 0 && (repo == nil || *repo == "") {
		return api.IssueFilter{}, goclikit.UsageError(errors.New("--path names a file or directory in one repo, so it needs --repo"))
	}
	filter := api.IssueFilter{
		Status:     v.status,
		Repo:       repo,
		Paths:      v.paths,
		Type:       v.issueType,
		Label:      v.label,
		Tag:        v.tag,
		Pursuit:    v.pursuit,
		Initiative: v.initiative,
		Parent:     v.parent,
		Band:       v.band,
		ClosedBy:   v.closedBy,
		Search:     v.search,
		Ref:        v.ref,
	}
	if f.Changed("blocked") {
		filter.Blocked = &v.blocked
	}
	if f.Changed("autofixable") {
		filter.Autofixable = &v.autofixable
	}
	return filter, nil
}

// honoredAutofixable refuses a reply an API that predates the filter answered
// unfiltered, which would hand an unattended fix the work kept from it.
func honoredAutofixable(want *bool, issues []api.Issue) error {
	if want == nil {
		return nil
	}
	for _, issue := range issues {
		if issue.IsAutofixable != *want {
			return fmt.Errorf("the API ignored --autofixable: #%d came back without a matching is_autofixable, so it predates the filter", issue.Number)
		}
	}
	return nil
}

// honoredPaths refuses a reply an API that predates the filter answered
// unfiltered, which would list every issue on the repo as one that meets a path.
func honoredPaths(repo *string, paths []string, issues []api.Issue) error {
	if len(paths) == 0 || repo == nil {
		return nil
	}
	meets := func(member api.FootprintMember) bool {
		return member.Repo == *repo && slices.ContainsFunc(member.Paths, func(held string) bool {
			return slices.ContainsFunc(paths, func(asked string) bool { return pathsMeet(held, repoPath(asked)) })
		})
	}
	for _, issue := range issues {
		if !slices.ContainsFunc(issue.Footprint, meets) {
			return fmt.Errorf("the API ignored --path: #%d came back naming no path that meets one asked for, so it predates the filter", issue.Number)
		}
	}
	return nil
}

// repoPath is asked as the API's normalized_path compares it, with no "." and no empty segment.
func repoPath(asked string) string {
	segments := strings.Split(strings.TrimSpace(asked), "/")
	return strings.Join(slices.DeleteFunc(segments, func(s string) bool { return s == "" || s == "." }), "/")
}

// pathsMeet says two repo paths name the same code: equal, or one a directory holding the other.
func pathsMeet(a, b string) bool {
	return a == b || strings.HasPrefix(a, b+"/") || strings.HasPrefix(b, a+"/")
}

// honoredBand refuses a reply an API that predates the filter answered
// unfiltered, which would list every band under the one asked for.
func honoredBand(want string, issues []api.Issue) error {
	if want == "" {
		return nil
	}
	for _, issue := range issues {
		if string(issue.EffectiveBand) != want {
			return fmt.Errorf("the API ignored --band: #%d came back in band %q, so it predates the filter", issue.Number, issue.EffectiveBand)
		}
	}
	return nil
}

func validateIssueType(f *pflag.FlagSet, name, value string) error {
	if !f.Changed(name) || slices.Contains(api.IssueTypes, value) {
		return nil
	}
	return goclikit.UsageError(fmt.Errorf("unknown type %q — one of: %s", value, strings.Join(api.IssueTypes, ", ")))
}

// issueZone is the calendar a deferral day is read in, which is this machine's.
func issueZone() api.DayZone { return api.DayZone(LocalZoneName()) }

// --- Reads over collections ---

func newIssuesListCommand() *cobra.Command {
	var (
		asJSON  bool
		filters issueFilterFlags
		limit   int
	)
	cmd := &cobra.Command{
		Use:   "list",
		Short: "List issues, open work first in queue order",
		Long: "Unclosed issues by default: incoming and open. Completed and canceled ones\n" +
			"accumulate without end, so --status asks for them. --search keeps the issues\n" +
			"whose title, description or acceptance holds every word, beside any other\n" +
			"filter. A double-quoted run inside it matches only as one phrase, typed as\n" +
			"--search '\"device login\"'. A word that is a number, as 2175 or #2175, also\n" +
			"matches that issue.\n" +
			"`slate search <words>` finds a record of any kind.\n" +
			"\n" +
			"Open work comes first in the order `slate next` takes it, then closed work,\n" +
			"latest first. The BAND column is how soon the issue pays back its cost at its\n" +
			"effective score now, and a * marks the score of its initiative, its parent, or\n" +
			"the work waiting on it. --band keeps one band: " + strings.Join(api.Bands, ", ") + ".\n" +
			"\n" +
			"--since/--until bound when an issue closed. Pair them with --status\n" +
			"completed to read a week's finished work.\n" +
			"\n" +
			"--closed-by matches the start of who closed an issue, so claude-code/ is\n" +
			"every attended Claude Code session. Who closed it takes one of these forms:\n" +
			"  claude-code/<session>                      an attended Claude Code session\n" +
			"  claude-code-unattended/<worker>/<session>  a session a named worker started\n" +
			"  claude-code-unattended/<session>           an unattended session, unnamed\n" +
			"  worker/<worker>                            a named worker running slate\n" +
			"  user@host                                  a person at a terminal\n" +
			"\n" +
			"--ref matches the start of a ref an issue carries, so capture/ is every\n" +
			"issue filed from an inbox capture.",
		Example: "  slate issues list\n" +
			"  slate issues list --repo webapp\n" +
			"  slate issues list --repo webapp --path src/routes --path src/app.py\n" +
			"  slate issues list --search routing --repo webapp --status all\n" +
			"  slate issues list --type decision\n" +
			"  slate issues list --status incoming\n" +
			"  slate issues list --blocked\n" +
			"  slate issues list --label agent-friction --band week\n" +
			"  slate issues list --status completed --since 2026-10-01 --json\n" +
			"  slate issues list --status completed --since 7d\n" +
			"  slate issues list --status completed --closed-by claude-code/\n" +
			"  slate issues list --status all --ref capture/",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			filter, err := filters.filter(cmd)
			if err != nil {
				return err
			}
			window, err := readWindow(cmd)
			if err != nil {
				return err
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if !cmd.Flags().Changed("status") {
				defer noteHiddenByStatus(cmd, "Completed and canceled issues")
			}
			if asJSON || selectsFields(cmd) {
				return printResource(cmd, func(ctx context.Context) error {
					_, err := client.ListIssues(ctx, filter, window, issueZone(), limitFlag(cmd))
					return err
				})
			}
			issues, err := client.ListIssues(cmd.Context(), filter, window, issueZone(), limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if err := honoredAutofixable(filter.Autofixable, issues); err != nil {
				return err
			}
			if err := honoredPaths(filter.Repo, filter.Paths, issues); err != nil {
				return err
			}
			if err := honoredBand(filter.Band, issues); err != nil {
				return err
			}
			if err := honoredGroupings(groupingFilter{filter.Tag, filter.Pursuit, filter.Ref}, issues, issueGrouped); err != nil {
				return err
			}
			printIssuesTable(cmd.OutOrStdout(), issues, time.Now())
			noteInheritedScore(cmd.ErrOrStderr(), slices.ContainsFunc(issues, isScoreInherited))
			return nil
		},
	}
	filters.register(cmd)
	addWindowFlags(cmd, "issues closed")
	cmd.Flags().BoolVar(&asJSON, "json", false, resourceListJSONHelp)
	addFieldsFlag(cmd)
	addLimitFlag(cmd, &limit)
	return cmd
}

// --- Reads of one issue ---

func newIssuesShowCommand() *cobra.Command {
	var (
		asJSON      bool
		changeCount int
	)
	cmd := &cobra.Command{
		Use:   "show <issue>...",
		Short: "Show an issue with its edges, children, documents, comments and changes",
		Long: "Several issues print each in turn, with a blank line between them, and the\n" +
			"first that fails to read ends the command. With --json each prints as its own\n" +
			"resource.",
		Example:     "  slate issues show 412\n  slate issues show 412 413\n  slate issues show 412 --json --changes 100",
		Args:        cobra.MinimumNArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			for i, arg := range args {
				if i > 0 && !asJSON {
					_, _ = fmt.Fprintln(cmd.OutOrStdout())
				}
				if err := showIssue(cmd, client, arg, asJSON, changeCount); err != nil {
					return err
				}
			}
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, resourceJSONHelp)
	addFieldsFlag(cmd)
	addChangesFlag(cmd, &changeCount)
	return cmd
}

// showIssue prints one issue as `slate issues show` prints it: its resource under --json, else
// its detail, its score and its latest changes.
func showIssue(cmd *cobra.Command, client *api.Client, ref string, asJSON bool, changeCount int) error {
	if asJSON || selectsFields(cmd) {
		return printResource(cmd, func(ctx context.Context) error {
			_, err := client.GetIssue(ctx, ref, issueZone(), changesAsked(cmd, changeCount))
			return err
		})
	}
	issue, err := client.GetIssue(cmd.Context(), ref, issueZone(), nil)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	changes, err := readChanges(cmd, client, issue.Number, changeCount)
	if err != nil {
		return err
	}
	defer noteChanges(cmd, changes)
	scoring := readScoring(cmd, client, issue.Number)
	out, now := cmd.OutOrStdout(), time.Now()
	printIssueDetail(out, issue, nil, now)
	printScoring(out, scoring)
	printChanges(out, changes, now)
	return nil
}

// --- Rendering ---

// footprintRepoLine is each repo of a footprint, with the commit that a commit
// link added it by.
func footprintRepoLine(footprint []api.FootprintMember) string {
	repos := make([]string, len(footprint))
	for i, member := range footprint {
		repos[i] = member.Repo
		if !member.IsDeclared {
			repos[i] += " (by commit " + member.JoinedBy[:min(len(member.JoinedBy), 7)] + ")"
		}
	}
	return strings.Join(repos, ", ")
}

// footprintMemberLines is one line for each member of a footprint: its repo, its paths, and
// whether it was declared or joined by a commit. Each line after the first starts under
// the header's value column.
func footprintMemberLines(footprint []api.FootprintMember) string {
	width := 0
	for _, member := range footprint {
		width = max(width, len(member.Repo))
	}
	lines := make([]string, len(footprint))
	for i, member := range footprint {
		joined := "declared"
		if !member.IsDeclared {
			joined = "by commit " + member.JoinedBy[:min(len(member.JoinedBy), 7)]
		}
		lines[i] = fmt.Sprintf("%-*s  %s   %s", width, member.Repo, orDash(strings.Join(member.Paths, ", ")), joined)
	}
	return strings.Join(lines, "\n"+strings.Repeat(" ", len("  ")+12+1))
}

// footprintPaths is each path of a footprint, written <repo>:<path> where the
// footprint reaches two or more repos.
func footprintPaths(footprint []api.FootprintMember) []string {
	var paths []string
	for _, member := range footprint {
		for _, path := range member.Paths {
			if len(footprint) > 1 {
				path = member.Repo + ":" + path
			}
			paths = append(paths, path)
		}
	}
	return paths
}

func printIssuesTable(out io.Writer, issues []api.Issue, now time.Time) {
	if len(issues) == 0 {
		_, _ = fmt.Fprintln(out, "No issues.")
		return
	}
	p, clip := gotermstyle.PaletteFor(out), clipsToTerminal(out)
	header := []string{"#", "BAND", "TYPE", "STATUS", "REPO"}
	rows := make([][]string, len(issues))
	for i, issue := range issues {
		repos := strings.Join(api.FootprintRepos(issue.Footprint), ",")
		rows[i] = []string{strconv.Itoa(issue.Number), bandCell(string(issue.EffectiveBand), issue.ScoreInheritedFrom), issue.Type, issue.Status, orDash(repos)}
	}
	widths := make([]int, len(header))
	for c := range header {
		column := []string{header[c]}
		for _, row := range rows {
			column = append(column, row[c])
		}
		widths[c] = widest(column)
	}

	line := make([]string, 0, len(header)+1)
	for c, title := range header {
		line = append(line, paint(p.Bold, title, widths[c]))
	}
	_, _ = fmt.Fprintln(out, strings.Join(append(line, p.Bold("TITLE")), "  "))
	plain := func(text string) string { return text }
	for i, issue := range issues {
		colors := []func(string) string{p.Cyan, bandColor(p, string(issue.EffectiveBand)), plain, plain, plain}
		line = line[:0]
		for c, cell := range rows[i] {
			line = append(line, paint(colors[c], cell, widths[c]))
		}
		title := issue.Title
		if notes := issueStateNotes(issue, now); len(notes) > 0 {
			title += "  [" + strings.Join(notes, "; ") + "]"
		}
		if clip {
			title = gotermstyle.Clip(title, lastColumnStart(widths))
		}
		_, _ = fmt.Fprintln(out, strings.Join(append(line, title), "  "))
	}
}

func isScoreInherited(issue api.Issue) bool {
	return issue.ScoreInheritedFrom != nil
}

func orDash(s string) string {
	if s == "" {
		return "—"
	}
	return s
}

func isClosedIssue(issue api.Issue) bool {
	return api.IssueClosed(issue.Status)
}

// issueStateNotes says why an unclosed issue is or is not ready, in the words a
// reader acts on. A closed issue needs none: its status says it.
func issueStateNotes(issue api.Issue, now time.Time) []string {
	if isClosedIssue(issue) {
		return nil
	}
	var notes []string
	if issue.Claim != nil {
		notes = append(notes, claimNote(*issue.Claim, now))
	}
	if held := blockers(issue); held != "" {
		notes = append(notes, "blocked by "+held)
	}
	if len(issue.MergeHeldBy) > 0 {
		numbers := make([]string, 0, len(issue.MergeHeldBy))
		for _, hold := range issue.MergeHeldBy {
			numbers = append(numbers, "#"+strconv.Itoa(hold.Number))
		}
		notes = append(notes, "merge waits on "+strings.Join(numbers, ", "))
	}
	if day := strValue(issue.DeferredUntilDate); day != "" && day > now.Local().Format(dayLayout) {
		notes = append(notes, "deferred until "+day)
	}
	if event := strValue(issue.WaitsOnEvent); event != "" {
		notes = append(notes, "waits on event: "+event)
	}
	if issue.OpenChildCount > 0 {
		notes = append(notes, fmt.Sprintf("%d open %s", issue.OpenChildCount, plural(issue.OpenChildCount, "child", "children")))
	}
	return notes
}

// closedNote says when the issue closed and who closed it, where each is known.
func closedNote(issue api.Issue, now time.Time) string {
	if issue.ClosedTS == nil {
		return ""
	}
	when := localClock(*issue.ClosedTS, now)
	if by := strValue(issue.ClosedBy); by != "" {
		return when + " by " + by
	}
	return when
}

// localClock prints an instant as a time of day when it falls today here, and
// with its day otherwise.
func localClock(t, now time.Time) string {
	local := t.Local()
	if local.Format(dayLayout) == now.Local().Format(dayLayout) {
		return local.Format("15:04")
	}
	return local.Format("2006-01-02 15:04")
}

// blockers names what holds an unclosed issue's start: each open issue it
// depends on, then each open record its initiative waits on. Empty means
// nothing does.
func blockers(issue api.Issue) string {
	var direct, waits []string
	var initiative int
	for _, blocker := range issue.BlockedBy {
		number := "#" + strconv.Itoa(blocker.Number)
		if blocker.ThroughInitiative == nil {
			direct = append(direct, number)
		} else {
			waits = append(waits, number)
			initiative = *blocker.ThroughInitiative
		}
	}
	var parts []string
	if len(direct) > 0 {
		parts = append(parts, strings.Join(direct, ", "))
	}
	if len(waits) > 0 {
		parts = append(parts, fmt.Sprintf("%s through initiative #%d", strings.Join(waits, ", "), initiative))
	}
	return strings.Join(parts, "; ")
}

func plural(n int, one, many string) string {
	if n == 1 {
		return one
	}
	return many
}

func summaryLine(summary api.IssueSummary) string {
	return fmt.Sprintf("%s %d %s", summaryMark(summary.Status), summary.Number, summary.Title)
}

// recordSummaryLine is summaryLine for a record of either kind, an initiative
// named as one.
func recordSummaryLine(summary api.RecordSummary) string {
	kind := ""
	if summary.Kind == api.RecordKindInitiative {
		kind = "initiative "
	}
	return fmt.Sprintf("%s %d %s%s", summaryMark(strValue(summary.Status)), summary.Number, kind, summary.Title)
}

func summaryMark(status string) string {
	switch status {
	case api.IssueStatusCompleted:
		return markCompleted
	case api.IssueStatusCanceled, api.InitiativeStatusDropped:
		return markArchived
	default:
		return markOpen
	}
}

func printIssueDetail(out io.Writer, issue api.IssueDetail, conditions []api.Condition, now time.Time) {
	_, _ = fmt.Fprintf(out, "#%d %s\n", issue.Number, issue.Title)
	field := func(label, value string) {
		if value != "" {
			_, _ = fmt.Fprintf(out, "  %-12s %s\n", label+":", value)
		}
	}
	field("type", issue.Type)
	status := issue.Status
	notes := issueStateNotes(api.Project[api.Issue](issue), now)
	if issue.IsReady {
		notes = append([]string{"ready"}, notes...)
	}
	if len(notes) > 0 {
		status += " — " + strings.Join(notes, "; ")
	}
	field("status", status)
	field("conditions", conditionsLine(gotermstyle.PaletteFor(out), conditions))
	field("closed", closedNote(api.Project[api.Issue](issue), now))
	field("reason", strValue(issue.StatusReason))
	if issue.DuplicateOf != nil {
		field("duplicate of", summaryLine(*issue.DuplicateOf))
	}
	field("band", withPin(scoreLine(api.Project[api.ScoreStanding](issue)), issue.PinnedTS, issue.PinnedBy, issue.PinnedVia))
	// The label is the footprint's key in the --json view, so a reader writes
	// its filter from either view.
	footprint := issue.Footprint
	if len(footprint) > 1 {
		field("footprint", footprintMemberLines(footprint))
	} else {
		field("footprint", orDash(footprintRepoLine(footprint)))
	}
	if issue.Initiative != nil {
		field("initiative", fmt.Sprintf("%d %s", issue.Initiative.Number, issue.Initiative.Name))
	}
	if !issue.IsAutofixable && !isClosedIssue(api.Project[api.Issue](issue)) {
		field("autofix", "off")
	}
	if issue.Parent != nil {
		field("parent", summaryLine(*issue.Parent))
	}
	if issue.DiscoveredFrom != nil {
		field("found in", summaryLine(*issue.DiscoveredFrom))
	}
	field("labels", strings.Join(issue.Labels, ", "))
	field("tags", issueTagsLine(api.Project[api.Issue](issue)))
	switch {
	case issue.Initiative != nil && len(issue.Pursuits) > 0:
		field("pursuits", fmt.Sprintf("%s (from %d)", pursuitList(issue.Pursuits), issue.Initiative.Number))
	case len(issue.Pursuits) > 0:
		field("pursuits", pursuitList(issue.Pursuits))
	}
	if len(footprint) <= 1 {
		field("paths", strings.Join(footprintPaths(footprint), ", "))
	}
	field("deferred", strValue(issue.DeferredUntilDate))
	field("waits on", strValue(issue.WaitsOnEvent))
	field("documents", documentsField(issue.Documents))
	field("created", localDay(issue.CreatedTS))
	field("last check", lastCheckNote(issue.LastCheck))
	field("check next", checkRequestNote(issue.CheckRequest))

	section := func(title, body string) {
		if body != "" {
			_, _ = fmt.Fprintf(out, "\n%s:\n%s\n", title, indent(body, "  "))
		}
	}
	section("Description", strValue(issue.Description))
	section("Acceptance", strValue(issue.Acceptance))

	edges := func(title string, summaries []api.IssueSummary) {
		if len(summaries) == 0 {
			return
		}
		_, _ = fmt.Fprintf(out, "\n%s (%d):\n", title, len(summaries))
		for _, summary := range summaries {
			_, _ = fmt.Fprintf(out, "  %s\n", summaryLine(summary))
		}
	}
	dependencyEdges := func(title string, ends []api.IssueDependencySummary) {
		if len(ends) == 0 {
			return
		}
		_, _ = fmt.Fprintf(out, "\n%s (%d):\n", title, len(ends))
		for _, end := range ends {
			_, _ = fmt.Fprintf(out, "  %s%s\n", summaryLine(api.Project[api.IssueSummary](end)), holdsNote(end))
		}
	}
	dependencyEdges("Depends on", issue.DependsOn)
	dependencyEdges("Blocks", issue.Blocks)
	edges("Children", issue.Children)
	records := func(title string, summaries []api.RecordSummary) {
		if len(summaries) == 0 {
			return
		}
		_, _ = fmt.Fprintf(out, "\n%s (%d):\n", title, len(summaries))
		for _, summary := range summaries {
			_, _ = fmt.Fprintf(out, "  %s\n", recordSummaryLine(summary))
		}
	}
	if issue.Initiative != nil {
		records(fmt.Sprintf("Initiative #%d waits on", issue.Initiative.Number), issue.InitiativeWaitsOn)
	}
	records("Initiatives waiting on it", issue.WaitingInitiatives)
	printRefs(out, issue.Refs)

	printRecordParts(out, api.Project[api.RecordParts](issue), now)
}

func indent(text, prefix string) string {
	lines := strings.Split(strings.TrimRight(text, "\n"), "\n")
	for i, line := range lines {
		if line != "" {
			lines[i] = prefix + line
		}
	}
	return strings.Join(lines, "\n")
}
