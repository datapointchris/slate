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

// defaultNextLimit caps `next`. The head of the queue is the answer, and the
// rows after it are context.
const defaultNextLimit = 10

func newNextCommand() *cobra.Command {
	var (
		asJSON    bool
		queue     readyQueueFlags
		step      string
		limit     int
		forRecord string
		rounds    bool
	)
	cmd := &cobra.Command{
		Use:   "next",
		Short: "Every kind of open work, in the order to take it",
		Long: "Ideas, initiatives and issues by score, each row with its step: discuss an\n" +
			"idea, decide a decision issue, build any other ready issue. An initiative\n" +
			"lists at the first step past its furthest checked one that it has not\n" +
			"marked not planned, beside its open issues, which list at build. One past\n" +
			"preflight lists through its issues, and at retro once none is open.\n" +
			"--step keeps one step's rows. Each initiative's issues run together where its\n" +
			"score puts it, in the order their ranks set, and `slate issues reorder` moves\n" +
			"one among them.\n" +
			"\n" +
			"An issue is ready when it is open, unblocked, not deferred past today, waits\n" +
			"on no outside event, and has no open children. Work a live claim holds is listed apart under Claimed, by\n" +
			"holder. A live claim on an initiative holds the ready issues to build in its\n" +
			"plan the same way, and `slate claims hold --next` gives them only to that\n" +
			"claim's holder. A row naming paths that a held issue on its repo also changes\n" +
			"says so, so the collision shows before anyone takes it.\n" +
			"\n" +
			"--repo, --type, --label, --autofixable and --free read only issues, so each\n" +
			"leaves the ideas and initiatives out. --free keeps the issues in no initiative,\n" +
			"and --free=false those in one. --tag keeps the ideas and initiatives carrying the\n" +
			"tag, and the issues carrying it or in an initiative that does. --pursuit\n" +
			"keeps the ideas and initiatives in the pursuit, and the issues of those\n" +
			"initiatives.\n" +
			"`slate claims hold --next` holds the head of\n" +
			"`slate next --step build` under the same flags. Reading the queue holds\n" +
			"nothing, so hold what you take before working it.\n" +
			"\n" +
			"Rows sort by the score an upkeep pass last placed, highest first, then the\n" +
			"unscored, oldest first. A record in the current phase of an active pursuit's\n" +
			"roadmap sorts ahead of both, scored or not: by its pursuit's focus factor,\n" +
			"then by the roadmap's records waiting on it, most first. The BAND column is\n" +
			"how soon the work pays back its cost at its score now: " + strings.Join(api.Bands, ", ") + ".\n" +
			"A * marks the score of its initiative, its parent, or the work waiting on it.\n" +
			"A band moves as scores move. A row moves when a pass places it again, and a\n" +
			"roadmap row also moves as its phase advances, as focus usage shifts between\n" +
			"pursuits, and as the roadmap's waits change.\n" +
			"--json carries each row's placed score in score. A pin sorts ahead of\n" +
			"every score, and a row it put there says `pinned`: the pinned record, its\n" +
			"initiative's issues, and what they wait on. --json names what set each row's\n" +
			"place, one hop back, in placed_by: " + strings.Join(api.PlacedByNames, ", ") + ".\n" +
			"raised_by names the parent or waiter, and the queue tab of `slate tui` reads\n" +
			"both out beside the row.\n" +
			"\n" +
			"--for reads the plan of one record: its own open work and every open issue it\n" +
			"transitively waits on, in any initiative or repo, ready or not, in queue order.\n" +
			"Each row says which of them it unblocks, and every row shows unless -n caps it.\n" +
			"The claim on the --for initiative moves none of it, so its holder reads the plan whole.\n" +
			"An issue that another claimed initiative's plan holds lists under Claimed,\n" +
			"naming that initiative and its holder, so two coordinators never both take it.\n" +
			"--rounds groups that plan by round: round 1 waits on nothing open, and each\n" +
			"later round waits only on rounds before it, so a round's issues can start together.\n" +
			"A claimed issue stays in its round, naming its holder.\n" +
			"A merge edge holds no start, so it moves no round, and the row names it instead.",
		Example: "  slate next\n" +
			"  slate next --for 1544\n" +
			"  slate next --for 1544 --rounds\n" +
			"  slate next --step build --limit 1\n" +
			"  slate next --step build --repo webapp --json\n" +
			"  slate next --step decide\n" +
			"  slate next --step preflight\n" +
			"  slate next --step build --autofixable --json\n" +
			"  slate next --free --autofixable --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			filter, err := queue.filter(cmd)
			if err != nil {
				return err
			}
			if cmd.Flags().Changed("step") && !slices.Contains(api.QueueSteps, step) {
				return goclikit.UsageError(fmt.Errorf("unknown step %q — one of: %s", step, strings.Join(api.QueueSteps, ", ")))
			}
			if rounds && !cmd.Flags().Changed("for") {
				return goclikit.UsageError(errors.New("--rounds groups one plan, so it needs --for <number>"))
			}
			var forNumber int
			if cmd.Flags().Changed("for") {
				forNumber, err = strconv.Atoi(strings.TrimPrefix(forRecord, "#"))
				if err != nil || forNumber < 1 {
					return goclikit.UsageError(fmt.Errorf("--for %q: a record number, such as 1544 or #1544", forRecord))
				}
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			queueFilter := api.QueueFilter{ReadyFilter: filter, Step: step, For: forNumber}
			if asJSON || selectsFields(cmd) {
				if !cmd.Flags().Changed("for") || cmd.Flags().Changed("limit") {
					queueFilter.Limit = &limit
				}
				var read api.Queue
				if err := printResource(cmd, func(ctx context.Context) error {
					var err error
					read, err = client.GetQueue(ctx, queueFilter, issueZone())
					return err
				}); err != nil {
					return err
				}
				if total := read.Listed.Total; selectsFields(cmd) && total != nil {
					shown := *total
					if queueFilter.Limit != nil {
						shown = min(*queueFilter.Limit, *total)
					}
					noteCappedRows(cmd, shown, *total)
				}
				return nil
			}
			read, err := client.GetQueue(cmd.Context(), queueFilter, issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if err := honoredGroupings(groupingFilter{tag: filter.Tag, pursuit: filter.Pursuit}, read.Rows(), queueRowGrouped); err != nil {
				return err
			}
			if err := honoredFree(filter.Free, read.Queue); err != nil {
				return err
			}
			if cmd.Flags().Changed("for") && !cmd.Flags().Changed("limit") {
				limit = len(read.Queue)
			}
			shown := read.Queue[:min(limit, len(read.Queue))]
			printed := api.Queue{Queue: shown, Claimed: read.Claimed}
			out, now := cmd.OutOrStdout(), time.Now()
			if rounds {
				printPlanRounds(out, printed)
				return nil
			}
			if len(read.Queue) == 0 {
				_, _ = fmt.Fprintln(out, "Nothing is queued.")
			} else if len(shown) > 0 {
				printQueueTable(out, shown, false, now)
			}
			if len(read.Claimed) > 0 {
				_, _ = fmt.Fprintln(out, "\nClaimed:")
				printQueueTable(out, read.Claimed, true, now)
			}
			noteInheritedScore(cmd.ErrOrStderr(), slices.ContainsFunc(printed.Rows(), func(row api.QueueRow) bool {
				return row.ScoreInheritedFrom != nil
			}))
			noteCappedRows(cmd, len(shown), len(read.Queue))
			return nil
		},
	}
	queue.register(cmd)
	cmd.Flags().StringVar(&step, "step", "", "Only rows at this step: "+strings.Join(api.QueueSteps, ", "))
	withFlagValues(cmd, "step", api.QueueSteps...)
	cmd.Flags().StringVar(&forRecord, "for", "", "Only this record's open work and every open issue it transitively waits on")
	cmd.Flags().BoolVar(&rounds, "rounds", false, "With --for, group the plan's issues by the round each can start in")
	cmd.Flags().BoolVar(&asJSON, "json", false, `Output {"queue": [...], "claimed": [...]}, each row with its record as its resource under resource, as JSON to stdout`)
	addFieldsFlag(cmd)
	addCapFlag(cmd, &limit, defaultNextLimit, "Maximum number of queued records to show; claimed work is always shown")
	return cmd
}

// queueRepoRunes is the widest a REPO cell prints on a terminal. It fits one
// long repo name, and cuts an initiative's list of repos, which would otherwise
// pad the column for every row and push TITLE past the screen's edge.
const queueRepoRunes = 24

// printQueueTable prints queue rows of every kind. held adds the HOLDER column
// the claimed rows are grouped by. On a terminal the REPO cell is cut to
// queueRepoRunes and the TITLE to the terminal's edge. Piped output keeps both
// whole.
func printQueueTable(out io.Writer, rows []api.QueueRow, held bool, now time.Time) {
	p, clip := gotermstyle.PaletteFor(out), clipsToTerminal(out)
	header := []string{"#", "KIND", "STEP", "BAND", "INITIATIVE", "REPO"}
	repoColumn := len(header) - 1
	if held {
		header = slices.Insert(header, 1, "HOLDER")
	}
	cells := make([][]string, len(rows))
	for i, row := range rows {
		cells[i] = queueRowCells(row)
		if clip {
			cells[i][repoColumn] = cutText(cells[i][repoColumn], queueRepoRunes)
		}
		if held {
			cells[i] = slices.Insert(cells[i], 1, strValue(row.Holder))
		}
	}
	widths := make([]int, len(header))
	for c := range header {
		column := []string{header[c]}
		for _, row := range cells {
			column = append(column, row[c])
		}
		widths[c] = widest(column)
	}

	line := make([]string, 0, len(header)+1)
	for c, title := range header {
		line = append(line, paint(p.Bold, title, widths[c]))
	}
	_, _ = fmt.Fprintln(out, strings.Join(append(line, p.Bold("TITLE")), "  "))
	bandColumn := slices.Index(header, "BAND")
	for i, row := range rows {
		line = line[:0]
		for c, cell := range cells[i] {
			color := func(text string) string { return text }
			switch c {
			case 0:
				color = p.Cyan
			case bandColumn:
				color = bandColor(p, row.Band)
			}
			line = append(line, paint(color, cell, widths[c]))
		}
		title := row.Title
		if notes := queueRowNotes(row, now); len(notes) > 0 {
			title += "  [" + strings.Join(notes, "; ") + "]"
		}
		if clip {
			title = gotermstyle.Clip(title, lastColumnStart(widths))
		}
		_, _ = fmt.Fprintln(out, strings.Join(append(line, title), "  "))
	}
}

// queueRowCells are a row's #, KIND, STEP, BAND, INITIATIVE and REPO.
func queueRowCells(row api.QueueRow) []string {
	band, initiative, repo := bandCell(row.Band, row.ScoreInheritedFrom), "—", "—"
	switch {
	case row.Issue != nil:
		if row.Issue.Initiative != nil {
			initiative = strconv.Itoa(row.Issue.Initiative.Number)
		}
		repo = orDash(strings.Join(api.FootprintRepos(row.Issue.Footprint), ", "))
	case row.Initiative != nil:
		repo = orDash(strings.Join(row.Initiative.Repos, ", "))
	}
	return []string{strconv.Itoa(row.Number), row.Kind, row.Step, band, initiative, repo}
}

// queueRowNotes says what the reader acts on before taking a row: its claim,
// what keeps a held issue from being ready, and each held issue changing the
// same code.
func queueRowNotes(row api.QueueRow, now time.Time) []string {
	var notes []string
	switch {
	case row.Issue != nil:
		notes = issueStateNotes(*row.Issue, now)
		if row.HeldThrough != nil {
			notes = append(notes, "in the plan of #"+strconv.Itoa(*row.HeldThrough))
		}
		if len(row.AlsoInClaimedPlans) > 0 {
			notes = append(notes, alsoInClaimedPlansNote(row.AlsoInClaimedPlans))
		}
	case row.Initiative != nil:
		if row.Initiative.Claim != nil {
			notes = append(notes, claimNote(*row.Initiative.Claim, now))
		}
		if waits := openWaits(row.Initiative.DependsOn); len(waits) > 0 {
			notes = append(notes, waitsOnNote(waits))
		}
		if open := row.Initiative.OpenCount; open > 0 {
			notes = append(notes, fmt.Sprintf("%d open %s", open, plural(open, "issue", "issues")))
		}
	case row.Idea != nil:
		if row.Idea.Claim != nil {
			notes = append(notes, claimNote(*row.Idea.Claim, now))
		}
	}
	for _, overlap := range row.Overlaps {
		notes = append(notes, overlapNote(overlap))
	}
	for _, overlap := range row.ReadyOverlaps {
		notes = append(notes, fmt.Sprintf("shares paths with ready #%d on %s", overlap.Number, strings.Join(overlap.Paths, ", ")))
	}
	if len(row.Unblocks) > 0 {
		waiting := make([]string, len(row.Unblocks))
		for i, number := range row.Unblocks {
			waiting[i] = "#" + strconv.Itoa(number)
		}
		notes = append(notes, "unblocks "+strings.Join(waiting, ", "))
	}
	if row.Pinned {
		notes = append([]string{pinnedNote(row)}, notes...)
	}
	return notes
}

// openWaits keeps each entry of an initiative's depends_on that still blocks its issues: an issue
// until it closes, an initiative until it finishes.
func openWaits(dependsOn []api.RecordSummary) []int {
	var open []int
	for _, record := range dependsOn {
		status := strValue(record.Status)
		switch record.Kind {
		case api.RecordKindIssue:
			if !api.IssueClosed(status) {
				open = append(open, record.Number)
			}
		case api.RecordKindInitiative:
			if !slices.Contains(api.InitiativeStatusesClosed, status) {
				open = append(open, record.Number)
			}
		}
	}
	return open
}

// waitsOnNote names each open record that blocks a row's initiative.
func waitsOnNote(numbers []int) string {
	refs := make([]string, len(numbers))
	for i, number := range numbers {
		refs[i] = "#" + strconv.Itoa(number)
	}
	return "waits on " + strings.Join(refs, ", ")
}

// pinnedNote names a pinned row, with the ref that carried an issue's own pin.
func pinnedNote(row api.QueueRow) string {
	if row.Issue != nil && row.Issue.PinnedVia != nil {
		return "pinned via " + *row.Issue.PinnedVia
	}
	return "pinned"
}

// readyQueueFlags narrow the ready issues, on `next` and `claims hold --next`.
type readyQueueFlags struct {
	repo        string
	issueType   string
	label       string
	tag         string
	pursuit     string
	initiative  string
	autofixable bool
	free        bool
}

// readyQueueFlagNames are refused by a hold that names its record.
func readyQueueFlagNames() []string {
	probe := &cobra.Command{}
	new(readyQueueFlags).register(probe)
	var names []string
	probe.Flags().VisitAll(func(f *pflag.Flag) { names = append(names, f.Name) })
	return names
}

func (v *readyQueueFlags) register(cmd *cobra.Command) {
	f := cmd.Flags()
	f.StringVar(&v.repo, "repo", "", "Only issues on this repo (empty string for issues on no repo)")
	f.StringVar(&v.issueType, "type", "", "Only issues of this type: "+strings.Join(api.IssueTypes, ", "))
	withFlagValues(cmd, "type", api.IssueTypes...)
	f.StringVar(&v.label, "label", "", "Only issues carrying this label")
	f.StringVar(&v.tag, "tag", "", tagFilterHelp)
	f.StringVar(&v.pursuit, "pursuit", "", pursuitFilterHelp)
	f.StringVar(&v.initiative, "initiative", "", "Only work in this initiative, by number, name or id")
	f.BoolVar(&v.autofixable, "autofixable", false, autofixableFilterHelp)
	f.BoolVar(&v.free, "free", false, "Only issues in no initiative; --free=false keeps those in one")
}

func (v *readyQueueFlags) filter(cmd *cobra.Command) (api.ReadyFilter, error) {
	if err := validateIssueType(cmd.Flags(), "type", v.issueType); err != nil {
		return api.ReadyFilter{}, err
	}
	repo, err := repoFlagValue(cmd, v.repo)
	if err != nil {
		return api.ReadyFilter{}, err
	}
	filter := api.ReadyFilter{
		Repo:       repo,
		Type:       v.issueType,
		Label:      v.label,
		Tag:        v.tag,
		Pursuit:    v.pursuit,
		Initiative: v.initiative,
	}
	if cmd.Flags().Changed("autofixable") {
		filter.Autofixable = &v.autofixable
	}
	if cmd.Flags().Changed("free") {
		filter.Free = &v.free
	}
	return filter, nil
}

// overlapNote names the held work changing a row's paths, who holds it, and
// every path the two share.
func overlapNote(overlap api.PathOverlap) string {
	return fmt.Sprintf("overlaps %s #%d held by %s on %s", overlap.Kind, overlap.Number, overlap.Holder, strings.Join(overlap.Paths, ", "))
}

// planRound is one round of a plan: the issues whose open dependencies all sit in rounds
// before it, so they can start together.
type planRound struct {
	Round  int             `json:"round"`
	Issues []planRoundItem `json:"issues"`
}

// planRoundItem is one issue of a round, with the plan's issues it waits on to start, After,
// and to merge, MergesAfter. A merge edge holds no start, so it moves no round.
type planRoundItem struct {
	row         api.QueueRow
	Number      int      `json:"number"`
	Title       string   `json:"title"`
	Repo        *string  `json:"repo"`
	Repos       []string `json:"repos"`
	Initiative  *int     `json:"initiative"`
	Holder      *string  `json:"holder"`
	After       []int    `json:"after"`
	MergesAfter []int    `json:"merges_after"`
}

// planRounds groups a `GET /queue?for_record=` read by round, in round order and each round in
// queue order, the held after the rest. A row with no round, such as the initiative's own, is
// left out.
func planRounds(read api.Queue) []planRound {
	rows := read.Rows()
	mergesAfter := map[int][]int{}
	for _, row := range rows {
		if row.Issue != nil {
			for _, held := range row.Issue.MergeHeldBy {
				mergesAfter[row.Number] = append(mergesAfter[row.Number], held.Number)
			}
		}
	}
	after := map[int][]int{}
	for _, row := range rows {
		for _, waiting := range row.Unblocks {
			if !slices.Contains(mergesAfter[waiting], row.Number) {
				after[waiting] = append(after[waiting], row.Number)
			}
		}
	}
	byRound := map[int][]planRoundItem{}
	last := 0
	for _, row := range rows {
		if row.Round == nil || row.Issue == nil {
			continue
		}
		item := planRoundItem{
			row: row, Number: row.Number, Title: row.Title, Repo: api.FirstDeclaredRepo(row.Issue.Footprint), Holder: row.Holder,
			Repos: api.FootprintRepos(row.Issue.Footprint),
			After: listed(after[row.Number]), MergesAfter: listed(mergesAfter[row.Number]),
		}
		if row.Issue.Initiative != nil {
			item.Initiative = &row.Issue.Initiative.Number
		}
		byRound[*row.Round] = append(byRound[*row.Round], item)
		last = max(last, *row.Round)
	}
	rounds := make([]planRound, 0, last)
	for round := 1; round <= last; round++ {
		rounds = append(rounds, planRound{Round: round, Issues: listed(byRound[round])})
	}
	return rounds
}

// alsoInClaimedPlansNote names each other claimed initiative whose plan holds a row that a --for read queues.
func alsoInClaimedPlansNote(plans []int) string {
	return "also in the claimed " + plural(len(plans), "plan", "plans") + " of " + numbered(plans)
}

func numbered(numbers []int) string {
	written := make([]string, len(numbers))
	for at, number := range numbers {
		written[at] = "#" + strconv.Itoa(number)
	}
	return strings.Join(written, ", ")
}

// printPlanRounds prints a plan's issues by round, each with its repo, its
// title, the issues it waits on to start and to merge, and its holder.
func printPlanRounds(out io.Writer, read api.Queue) {
	rounds := planRounds(read)
	if len(rounds) == 0 {
		_, _ = fmt.Fprintln(out, "No open issue in this plan.")
		return
	}
	for _, round := range rounds {
		_, _ = fmt.Fprintf(out, "round %d\n", round.Round)
		for _, item := range round.Issues {
			waits := ""
			if len(item.After) > 0 {
				waits = "  after " + numbered(item.After)
			}
			if len(item.MergesAfter) > 0 {
				waits += "  merges after " + numbered(item.MergesAfter)
			}
			if item.Holder != nil {
				waits += "  held by " + *item.Holder
			}
			if plans := item.row.AlsoInClaimedPlans; len(plans) > 0 {
				waits += "  " + alsoInClaimedPlansNote(plans)
			}
			_, _ = fmt.Fprintf(out, "  #%d  %s  %s%s\n", item.Number, orDash(strings.Join(item.Repos, ",")), item.Title, waits)
		}
	}
}

// honoredFree refuses a reply an API that predates the filter answered
// unfiltered, which would hand an initiative's issue, or an idea, to --free.
func honoredFree(want *bool, rows []api.QueueRow) error {
	if want == nil {
		return nil
	}
	for _, row := range rows {
		if row.Issue == nil || (row.Issue.Initiative == nil) != *want {
			return fmt.Errorf("the API ignored --free: #%d came back as a %s that does not match it, so it predates the filter", row.Number, row.Kind)
		}
	}
	return nil
}
