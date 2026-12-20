package cli

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	tea "charm.land/bubbletea/v2"
	"github.com/datapointchris/gotermboard"
	"github.com/datapointchris/gotermboard/markdown"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

const tabRounds = "rounds"

// roundsSchemaVersion versions what --json prints, whose shape tui-rounds.schema.json describes.
const roundsSchemaVersion = 1

var roundsColumns = []gotermboard.Column{
	{Title: "#"},
	{Title: "REPO", Max: 22},
	{Title: "AFTER", Max: 30},
	{Title: "TITLE", Max: queueTitleShown},
	{Title: ""},
}

// roundsRead is one plan's open work as `GET /queue?for_record=` answers it, and which plan.
type roundsRead struct {
	plan  int
	queue api.Queue
}

// roundsBoard is the rounds tab: one plan's open issues by the round each can start in. Its
// reads run off the program's goroutine and touch only their sources, the plan and their
// failures. The keys and Frame run on it.
type roundsBoard struct {
	cut    *gotermboard.Source[api.SharedPaths]
	rounds *gotermboard.Source[roundsRead]
	// plan is the initiative whose rounds the tab reads, nil until --for, a jump, a key or the
	// first plan of the plans tab's cut names one.
	plan          atomic.Pointer[int]
	markdown      *markdown.Renderer
	roundsFailure error
}

func newRoundsBoard(client *api.Client, plan int, pursuit string) *roundsBoard {
	b := &roundsBoard{markdown: markdown.New(nil)}
	if plan > 0 {
		b.plan.Store(&plan)
	}
	sharedPaths := func(ctx context.Context) (api.SharedPaths, error) {
		read, err := client.GetSharedPaths(ctx, pursuit)
		var apiErr *transport.APIError
		if errors.As(err, &apiErr) && apiErr.NotFound() {
			err = errSharedPathsUnanswered
		}
		return read, err
	}
	b.cut = gotermboard.NewSource("plans", boardTextReadEvery, func(ctx context.Context) (api.SharedPaths, string, error) {
		read, err := sharedPaths(ctx)
		return read, "", err
	})
	b.rounds = gotermboard.NewSource("rounds", boardReadEvery, func(ctx context.Context) (roundsRead, string, error) {
		if b.plan.Load() == nil {
			cut, err := sharedPaths(ctx)
			if err != nil || len(cut.Plans) == 0 {
				b.roundsFailure = err
				return roundsRead{}, "", err
			}
			b.plan.CompareAndSwap(nil, &cut.Plans[0].Number)
		}
		plan := *b.plan.Load()
		read, err := client.GetQueue(ctx, api.QueueFilter{For: plan}, issueZone())
		b.roundsFailure = err
		return roundsRead{plan: plan, queue: read}, "", err
	})
	return b
}

// Sources is gotermboard.Board's.
func (b *roundsBoard) Sources() []gotermboard.Refresher {
	return []gotermboard.Refresher{b.rounds, b.cut}
}

// Groupings is gotermboard.Board's.
func (b *roundsBoard) Groupings() []string { return nil }

// readOnce reads the rounds and the cut, whose plans name the plan read. It exits only on the
// rounds' failure, because --for reads a plan the cut need not hold.
func (b *roundsBoard) readOnce(ctx context.Context) error {
	gotermboard.RefreshAll(ctx, b.rounds, b.cut)
	return b.roundsFailure
}

// EntityKinds is gotermboard.EntityBoard's.
func (b *roundsBoard) EntityKinds() []string { return []string{entityKindPlan} }

// ShowEntity is gotermboard.EntityBoard's: the tab reads the plan sought, and so shows it whole.
func (b *roundsBoard) ShowEntity(ref gotermboard.EntityRef) bool {
	number, ok := soughtNumber(&ref, entityKindPlan)
	if !ok {
		return false
	}
	b.plan.Store(&number)
	b.rounds.Force()
	return true
}

// showing is the number of the plan being read, 0 until one is named.
func (b *roundsBoard) showing() int {
	if plan := b.plan.Load(); plan != nil {
		return *plan
	}
	return 0
}

// Actions is gotermboard.Keyed's.
func (b *roundsBoard) Actions() []gotermboard.Action {
	stepped := func(by int) func(*gotermboard.Model) tea.Cmd {
		return func(m *gotermboard.Model) tea.Cmd {
			plans := b.cut.Value().Plans
			if len(plans) == 0 {
				m.Say("The plans of the cut are still being read")
				return nil
			}
			at := slices.IndexFunc(plans, func(plan api.SharedPathsPlan) bool { return plan.Number == b.showing() })
			next := plans[(max(at, 0)+by+len(plans))%len(plans)].Number
			if at < 0 && by > 0 {
				next = plans[0].Number
			}
			b.plan.Store(&next)
			b.rounds.Force()
			m.Rebuild()
			return nil
		}
	}
	return []gotermboard.Action{
		{Keys: []string{"h", "left"}, Label: "read the plan before in the cut of the plans tab", Footer: "h/l plan", Run: stepped(-1)},
		{Keys: []string{"l", "right"}, Label: "read the plan after in the cut of the plans tab", Run: stepped(1)},
	}
}

// planTitle is the plan's name, from its own row in the read or the cut, else empty.
func (b *roundsBoard) planTitle(read roundsRead) string {
	for _, row := range read.queue.Rows() {
		if row.Kind == api.RecordKindInitiative && row.Number == read.plan {
			return row.Title
		}
	}
	for _, plan := range b.cut.Value().Plans {
		if plan.Number == read.plan {
			return plan.Name
		}
	}
	return ""
}

// Frame is gotermboard.Board's.
func (b *roundsBoard) Frame(now time.Time, _ string) gotermboard.Frame {
	frame := gotermboard.Frame{Columns: roundsColumns}
	status := b.rounds.Status()
	read := b.rounds.Value()
	if status.ReadAt.IsZero() {
		frame.Strip = []gotermboard.Line{b.stripLine(now, read, nil)}
		if status.Fault != "" {
			frame.Strip = append(frame.Strip, gotermboard.Line{})
			frame.Groups = []gotermboard.Group{tabNotice(tabRounds, gotermboard.C("The rounds are unread: "+status.Fault, gotermboard.Red))}
		}
		return frame
	}
	rounds := planRounds(read.queue)
	frame.Strip = []gotermboard.Line{b.stripLine(now, read, rounds), {}}
	if read.plan == 0 {
		frame.Groups = []gotermboard.Group{tabNotice(tabRounds, gotermboard.C("No active initiative is claimed or in the order, so no plan is named.", dimCode))}
		return frame
	}
	var parts []gotermboard.Group
	for _, round := range rounds {
		group := gotermboard.Group{
			Key: "round:" + strconv.Itoa(round.Round), Heading: true, Still: true,
			Title: gotermboard.Line{gotermboard.C(fmt.Sprintf("round %d · %d %s", round.Round, len(round.Issues), plural(len(round.Issues), "issue", "issues")), groupTone)},
		}
		for _, item := range round.Issues {
			group.Rows = append(group.Rows, b.roundRow(read.plan, item))
		}
		parts = append(parts, group)
	}
	frame.Groups = underColumnTitles(tabRounds, parts)
	if len(rounds) == 0 {
		frame.Groups = []gotermboard.Group{tabNotice(tabRounds, gotermboard.C("No open issue in this plan.", dimCode))}
	}
	return frame
}

func (b *roundsBoard) stripLine(now time.Time, read roundsRead, rounds []planRound) gotermboard.Line {
	line := gotermboard.Line{
		gotermboard.C("slate · rounds", gotermboard.Bold),
		gotermboard.C("   "+now.Format("15:04:05")+"   ", ""),
	}
	if plan := b.showing(); plan != 0 {
		line = append(line, gotermboard.C("plan ", dimCode), gotermboard.C(strconv.Itoa(plan), gotermboard.BoldYellow))
		if read.plan == plan {
			line = append(line, gotermboard.C(" "+b.planTitle(read), gotermboard.Bold))
		} else {
			line = append(line, gotermboard.C(" reading…", dimCode))
		}
		line = append(line, gotermboard.C("   ", ""))
	}
	if rounds != nil && read.plan == b.showing() {
		issues, held := 0, 0
		for _, round := range rounds {
			issues += len(round.Issues)
			for _, item := range round.Issues {
				if item.Holder != nil {
					held++
				}
			}
		}
		line = append(line, gotermboard.C(fmt.Sprintf("%d %s · %d %s · %d held   ",
			len(rounds), plural(len(rounds), "round", "rounds"), issues, plural(issues, "issue", "issues"), held), ""))
	}
	return append(line, gotermboard.ReadStatus([]gotermboard.Status{b.rounds.Status(), b.cut.Status()}, now)...)
}

// roundNote is what follows the title: who holds the issue, what it merges after, and the
// initiative it sits in where that is not the plan.
func roundNote(plan int, item planRoundItem) gotermboard.Cell {
	var said []string
	if item.Holder != nil {
		said = append(said, "held by "+shortHolder(*item.Holder))
	}
	if len(item.MergesAfter) > 0 {
		said = append(said, "merges after "+numbered(item.MergesAfter))
	}
	if item.Initiative != nil && *item.Initiative != plan {
		said = append(said, "in initiative "+strconv.Itoa(*item.Initiative))
	} else if item.Initiative == nil {
		said = append(said, "in no initiative")
	}
	code := dimCode
	if item.Holder != nil {
		code = gotermboard.Yellow
	}
	return gotermboard.C(strings.Join(said, " · "), code)
}

// roundRow is an issue on the columns. Enter opens its paths and description.
func (b *roundsBoard) roundRow(plan int, item planRoundItem) gotermboard.Row {
	after := gotermboard.C("—", dimCode)
	if len(item.After) > 0 {
		after = gotermboard.C(numbered(item.After), "")
	}
	refs := []gotermboard.EntityRef{recordEntity(entityKindIssue, item.Number)}
	if item.Initiative != nil {
		refs = append(refs, recordEntity(entityKindInitiative, *item.Initiative))
	}
	return gotermboard.Row{
		Key:      "round-issue:" + strconv.Itoa(item.Number),
		Entities: refs,
		Cells: []gotermboard.Cell{
			gotermboard.C(strconv.Itoa(item.Number), gotermboard.Cyan),
			gotermboard.C(orDash(strings.Join(item.Repos, ",")), dimCode),
			after,
			gotermboard.C(item.Title, ""),
			roundNote(plan, item),
		},
		Text:        strings.Join(append([]string{filterNumber(item.Number), item.Title}, item.Repos...), " "),
		ReaderTitle: "issue " + strconv.Itoa(item.Number),
		Document:    func(width int) []gotermboard.Line { return b.roundIssueRead(item, width) },
	}
}

// roundIssueRead is an issue of a round whole: what it waits on, its paths and its description.
func (b *roundsBoard) roundIssueRead(item planRoundItem, width int) []gotermboard.Line {
	width = min(width, readingWidth)
	lines := slices.Concat(b.markdown.Lines("# "+item.Title, width), []gotermboard.Line{
		{gotermboard.C("repo         ", dimCode), gotermboard.C(orDash(strings.Join(item.Repos, ", ")), "")},
		{gotermboard.C("after        ", dimCode), gotermboard.C(orDash(numbered(item.After)), "")},
		{gotermboard.C("merges after ", dimCode), gotermboard.C(orDash(numbered(item.MergesAfter)), "")},
	})
	if item.Holder != nil {
		lines = append(lines, gotermboard.Line{gotermboard.C("held by      ", dimCode), gotermboard.C(*item.Holder, gotermboard.Yellow)})
	}
	if issue := item.row.Issue; issue != nil {
		if paths := footprintPaths(api.Footprint(issue.Footprint, issue.Repo, issue.Paths)); len(paths) > 0 {
			lines = append(lines, gotermboard.Line{}, heading("Paths · "+strconv.Itoa(len(paths))))
			for _, path := range paths {
				lines = append(lines, plainLine("  "+path))
			}
		}
	}
	lines = append(lines, gotermboard.Line{})
	if issue := item.row.Issue; issue != nil && strings.TrimSpace(strValue(issue.Description)) != "" {
		return append(lines, b.markdown.Lines(*issue.Description, width)...)
	}
	return append(lines, dimLine("No description."))
}

// roundsSnapshot is what --json prints, as tui-rounds.schema.json describes it.
type roundsSnapshot struct {
	SchemaVersion int                  `json:"schema_version"`
	TakenAt       time.Time            `json:"taken_at"`
	Tab           string               `json:"tab"`
	Plan          *roundsPlan          `json:"plan"`
	Rounds        []planRound          `json:"rounds"`
	Reads         []gotermboard.Status `json:"reads"`
}

// roundsPlan is the initiative whose rounds the tab draws.
type roundsPlan struct {
	Number int    `json:"number"`
	Title  string `json:"title"`
}

// Snapshot is what --json prints of the tab.
func (b *roundsBoard) Snapshot(now time.Time) roundsSnapshot {
	read := b.rounds.Value()
	snapshot := roundsSnapshot{
		SchemaVersion: roundsSchemaVersion, TakenAt: now, Tab: tabRounds,
		Rounds: listed(planRounds(read.queue)),
		Reads:  []gotermboard.Status{b.rounds.Status(), b.cut.Status()},
	}
	if read.plan != 0 {
		snapshot.Plan = &roundsPlan{Number: read.plan, Title: b.planTitle(read)}
	}
	return snapshot
}
