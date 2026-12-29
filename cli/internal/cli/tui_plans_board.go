package cli

import (
	"cmp"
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

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

const tabPlans = "plans"

// plansSchemaVersion versions what --json prints, whose shape tui-plans.schema.json describes.
const plansSchemaVersion = 1

// planNameFloor is the narrowest that the PLAN column draws beside a matrix too wide for the
// screen. It is also the least that gotermboard keeps for a table's last column before it narrows
// the others, so the plan's number is never the column that gives way.
const planNameFloor = 24

// rowLead is what gotermboard draws ahead of a plans row's number: the cursor bar, the chevron
// and one level of nesting.
const rowLead = 6

// matrixGap is the blank columns that gotermboard draws ahead of each column past the first.
const matrixGap = 2

// planKeyPrefix leads a plans row's key, which ends in its initiative's number.
const planKeyPrefix = "plan:"

// errSharedPathsUnanswered is an API older than the shared paths, which answers their path as
// an initiative it cannot find.
var errSharedPathsUnanswered = errors.New("this API answers no shared paths, so it is older than this CLI")

// plansBoard is the plans tab: a design structure matrix of a cut of the active initiatives.
// Each cell counts the distinct paths shared by two plans' open issues, ready or blocked. Its reads run
// off the program's goroutine and touch only their sources, the pursuit and their failure.
type plansBoard struct {
	shared   *gotermboard.Source[api.SharedPaths]
	pursuits *gotermboard.Source[[]api.Pursuit]
	// pursuit names the pursuit whose active initiatives make the cut, and "" the default cut.
	pursuit atomic.Pointer[string]
	// column is the plan whose cell on each row enter opens, by its number. It belongs to the
	// program's goroutine, with the keys and Frame.
	column int
	// width is the screen's, as Look last heard it. It belongs to the program's goroutine.
	width         int
	sharedFailure error
}

func newPlansBoard(client *api.Client, pursuit string) *plansBoard {
	b := &plansBoard{}
	b.pursuit.Store(&pursuit)
	b.shared = gotermboard.NewSource("shared paths", boardTextReadEvery, readsAs(tabPlans, func(ctx context.Context) (api.SharedPaths, string, error) {
		read, err := client.GetSharedPaths(ctx, *b.pursuit.Load())
		var apiErr *transport.APIError
		if errors.As(err, &apiErr) && apiErr.NotFound() {
			err = errSharedPathsUnanswered
		}
		b.sharedFailure = err
		return read, "", err
	}))
	b.pursuits = gotermboard.NewSource("pursuits", boardTextReadEvery, readsAs(tabPlans, func(ctx context.Context) ([]api.Pursuit, string, error) {
		read, err := client.ListPursuits(ctx, "", nil)
		return read, "", err
	}))
	return b
}

// Sources is gotermboard.Board's.
func (b *plansBoard) Sources() []gotermboard.Refresher {
	return []gotermboard.Refresher{b.shared, b.pursuits}
}

// Groupings is gotermboard.Board's.
func (b *plansBoard) Groupings() []string { return nil }

// Look is gotermboard.LookBoard's. The tab keeps the screen's width for the matrix, so it draws
// no side panel, and enter opens a row's paths in place.
func (b *plansBoard) Look(width int) gotermboard.Look {
	b.width = width
	return gotermboard.Look{NoSidePanel: true}
}

// matrixWindow is the plan columns that fit in width beside a whole number and a name of at
// least planNameFloor: the place in the cut of the first one, and how many. The window holds the
// column at, as near its middle as the cut allows.
func matrixWindow(plans []api.SharedPathsPlan, at, width int) (first, shown int) {
	digits := 1
	for _, plan := range plans {
		digits = max(digits, len(strconv.Itoa(plan.Number)))
	}
	room := width - rowLead - digits - matrixGap - planNameFloor
	shown = min(max(room/(digits+matrixGap), 1), len(plans))
	first = min(max(at-shown/2, 0), len(plans)-shown)
	return first, shown
}

func (b *plansBoard) readOnce(ctx context.Context) error {
	gotermboard.RefreshAll(ctx, b.shared)
	return b.sharedFailure
}

// sharedBetween is each pair's paths, keyed both ways round.
func sharedBetween(read api.SharedPaths) map[[2]int][]string {
	shared := make(map[[2]int][]string, 2*len(read.Pairs))
	for _, pair := range read.Pairs {
		pairing := api.Project[[2]int](pair.Initiatives)
		a, b := pairing[0], pairing[1]
		shared[[2]int{a, b}], shared[[2]int{b, a}] = pair.Paths, pair.Paths
	}
	return shared
}

// columnAt is the place in the cut of the plan the column names, the first where the cut has
// lost it.
func (b *plansBoard) columnAt(read api.SharedPaths) int {
	return max(slices.IndexFunc(read.Plans, func(plan api.SharedPathsPlan) bool { return plan.Number == b.column }), 0)
}

// Actions is gotermboard.Keyed's.
func (b *plansBoard) Actions() []gotermboard.Action {
	moved := func(by int) func(*gotermboard.Model) tea.Cmd {
		return func(m *gotermboard.Model) tea.Cmd {
			read := b.shared.Value()
			if len(read.Plans) > 0 {
				b.column = read.Plans[min(max(b.columnAt(read)+by, 0), len(read.Plans)-1)].Number
			}
			m.Rebuild()
			return nil
		}
	}
	return []gotermboard.Action{
		{Keys: []string{"h", "left"}, Label: "move the column to the plan before, whose cell enter opens", Footer: "h/l column", Run: moved(-1)},
		{Keys: []string{"l", "right"}, Label: "move the column to the plan after, whose cell enter opens", Run: moved(1)},
		{
			Keys: []string{"r"}, Label: "open the rounds tab on the row's plan", Footer: "r rounds",
			Run: func(m *gotermboard.Model) tea.Cmd {
				number, _ := numberFromKey(m.Cursor(), planKeyPrefix)
				return gotermboard.GoTo(tabRounds, recordEntity(entityKindPlan, number))
			},
			Applies: func(m *gotermboard.Model) bool {
				_, on := numberFromKey(m.Cursor(), planKeyPrefix)
				return on
			},
		},
		{
			Keys: []string{"u"}, Label: "narrow the cut to the next pursuit's active initiatives, and after the last to the default cut", Footer: "u pursuit",
			Run: func(m *gotermboard.Model) tea.Cmd {
				choices := slices.SortedFunc(slices.Values(b.pursuits.Value()), func(a, b api.Pursuit) int {
					return cmp.Or(cmp.Compare(a.Name, b.Name), cmp.Compare(a.Number, b.Number))
				})
				names := make([]string, len(choices))
				for at, pursuit := range choices {
					names[at] = pursuit.Name
				}
				next := ""
				if at := nextChoice(slices.Index(names, *b.pursuit.Load()), len(names)); at >= 0 {
					next = names[at]
				}
				b.pursuit.Store(&next)
				b.shared.Force()
				m.Rebuild()
				return nil
			},
		},
	}
}

// Frame is gotermboard.Board's.
func (b *plansBoard) Frame(now time.Time, _ string) gotermboard.Frame {
	status := b.shared.Status()
	if status.ReadAt.IsZero() {
		frame := gotermboard.Frame{Columns: []gotermboard.Column{{Title: ""}}, Strip: []gotermboard.Line{b.stripLine(now, nil)}}
		if status.Fault != "" {
			frame.Strip = append(frame.Strip, gotermboard.Line{})
			frame.Groups = []gotermboard.Group{tabNotice(tabPlans, gotermboard.C("The shared paths are unread: "+status.Fault, gotermboard.Red))}
		}
		return frame
	}
	read := b.shared.Value()
	first, shown := matrixWindow(read.Plans, b.columnAt(read), b.width)
	window := read.Plans[first : first+shown]
	columns := []gotermboard.Column{{Title: ""}}
	for _, plan := range window {
		columns = append(columns, gotermboard.Column{Title: strconv.Itoa(plan.Number), Right: true})
	}
	columns = append(columns, gotermboard.Column{Title: "PLAN"})
	frame := gotermboard.Frame{Columns: columns, Strip: []gotermboard.Line{b.stripLine(now, &read), b.columnLine(read, first, shown), {}}}
	shared := sharedBetween(read)
	claimed := gotermboard.Group{Key: "plans:claimed", Heading: true, Still: true}
	rest := gotermboard.Group{Key: "plans:rest", Heading: true, Still: true}
	for _, plan := range read.Plans {
		if plan.Holder != nil {
			claimed.Rows = append(claimed.Rows, b.planRow(read, window, shared, plan))
		} else {
			rest.Rows = append(rest.Rows, b.planRow(read, window, shared, plan))
		}
	}
	claimed.Title = gotermboard.Line{gotermboard.C(fmt.Sprintf("claimed · %d", len(claimed.Rows)), groupTone)}
	restLabel := "next in the order"
	if read.Pursuit != nil {
		restLabel = "unclaimed in " + read.Pursuit.Name
	}
	rest.Title = gotermboard.Line{gotermboard.C(fmt.Sprintf("%s · %d", restLabel, len(rest.Rows)), groupTone)}
	var parts []gotermboard.Group
	if len(claimed.Rows) > 0 {
		parts = append(parts, claimed)
	}
	if len(rest.Rows) > 0 || len(claimed.Rows) == 0 {
		if len(read.Plans) == 0 {
			rest.Below = []gotermboard.Line{dimLine("No active initiative is in this cut.")}
		}
		parts = append(parts, rest)
	}
	frame.Groups = underColumnTitles(tabPlans, parts)
	return frame
}

// underColumnTitles nests a tab's groups under one untitled group. That group's header line
// carries the column titles, and nested labels leave the first column as narrow as its cells.
func underColumnTitles(tab string, parts []gotermboard.Group) []gotermboard.Group {
	return []gotermboard.Group{{Key: tab + ":titles", Heading: true, Still: true, Groups: parts}}
}

// tabNotice says why a tab's table holds no row, where the rows would be.
func tabNotice(tab string, said gotermboard.Cell) gotermboard.Group {
	return gotermboard.Group{
		Key: tab, Title: gotermboard.Line{gotermboard.C(tab, groupTone)},
		Heading: true, Still: true, Below: []gotermboard.Line{{said}},
	}
}

// cutLabel names the cut a read drew.
func cutLabel(read api.SharedPaths) string {
	if read.Pursuit != nil {
		return "every active initiative in " + read.Pursuit.Name
	}
	if read.NextInOrder != nil {
		return fmt.Sprintf("the claimed and the next %d in the order", *read.NextInOrder)
	}
	return "the claimed and the next in the order"
}

func (b *plansBoard) stripLine(now time.Time, read *api.SharedPaths) gotermboard.Line {
	line := gotermboard.Line{
		gotermboard.C("slate · plans", gotermboard.Bold),
		gotermboard.C("   "+now.Format("15:04:05")+"   ", ""),
	}
	if read != nil {
		line = append(line, gotermboard.C(fmt.Sprintf("%d %s · %d %s share paths · %s   ",
			len(read.Plans), plural(len(read.Plans), "plan", "plans"), len(read.Pairs), plural(len(read.Pairs), "pair", "pairs"), cutLabel(*read)), ""))
	}
	pursuit := cmp.Or(*b.pursuit.Load(), "all")
	line = append(line, gotermboard.C("pursuit ", dimCode), gotermboard.C(pursuit, narrowingCode(pursuit != "all")), gotermboard.C("   ", ""))
	return append(line, gotermboard.ReadStatus([]gotermboard.Status{b.shared.Status(), b.pursuits.Status()}, now)...)
}

// columnLine names the column's plan, whose cell enter opens on any row. Where the screen holds
// fewer plan columns than the cut, it names the range drawn.
func (b *plansBoard) columnLine(read api.SharedPaths, first, shown int) gotermboard.Line {
	if len(read.Plans) == 0 {
		return gotermboard.Line{}
	}
	plan := read.Plans[b.columnAt(read)]
	line := gotermboard.Line{
		gotermboard.C("column ", dimCode),
		gotermboard.C(strconv.Itoa(plan.Number), gotermboard.BoldYellow),
		gotermboard.C(" "+plan.Name, ""),
	}
	if shown < len(read.Plans) {
		line = append(line, gotermboard.C(fmt.Sprintf("   plans %d to %d of %d in the matrix, h and l move it", first+1, first+shown, len(read.Plans)), dimCode))
	}
	return line
}

// planRow is a plan's number, then its count of shared paths against each plan in the window,
// then its name. The column's cells draw bold, so the cell enter opens shows on every row.
func (b *plansBoard) planRow(read api.SharedPaths, window []api.SharedPathsPlan, shared map[[2]int][]string, plan api.SharedPathsPlan) gotermboard.Row {
	column := read.Plans[b.columnAt(read)].Number
	number := gotermboard.C(strconv.Itoa(plan.Number), gotermboard.Cyan)
	if plan.Holder != nil {
		number = gotermboard.C(strconv.Itoa(plan.Number), gotermboard.Yellow)
	}
	cells := []gotermboard.Cell{number}
	for _, other := range window {
		cells = append(cells, matrixCell(plan.Number, other.Number, len(shared[[2]int{plan.Number, other.Number}]), other.Number == column))
	}
	cells = append(cells, gotermboard.C(plan.Name, gotermboard.Bold))
	text := []string{filterNumber(plan.Number), plan.Name}
	if plan.Holder != nil {
		text = append(text, *plan.Holder)
	}
	return gotermboard.Row{
		Key:         planKeyPrefix + strconv.Itoa(plan.Number),
		Entities:    []gotermboard.EntityRef{recordEntity(entityKindInitiative, plan.Number), recordEntity(entityKindPlan, plan.Number)},
		Cells:       cells,
		Text:        strings.Join(text, " "),
		ReaderTitle: "plan " + strconv.Itoa(plan.Number),
		Document:    func(int) []gotermboard.Line { return b.planPaths(read, shared, plan) },
	}
}

// matrixCell is one cell of the matrix: · on the diagonal, the count where two plans share
// paths, and blank where they share none, a dim guide down the column.
func matrixCell(row, column, count int, onColumn bool) gotermboard.Cell {
	switch {
	case row == column:
		return gotermboard.C("·", dimCode)
	case count > 0 && onColumn:
		return gotermboard.C(strconv.Itoa(count), gotermboard.BoldYellow)
	case count > 0:
		return gotermboard.C(strconv.Itoa(count), "")
	case onColumn:
		return gotermboard.C("┊", dimCode)
	}
	return gotermboard.C("", "")
}

// planPaths is what enter opens on a row: the paths of its cell on the column, then every
// plan in the cut whose open issues share paths with this one's, the most shared first.
func (b *plansBoard) planPaths(read api.SharedPaths, shared map[[2]int][]string, plan api.SharedPathsPlan) []gotermboard.Line {
	column := read.Plans[b.columnAt(read)]
	held := "unclaimed"
	if plan.Holder != nil {
		held = "held by " + shortHolder(*plan.Holder)
	}
	lines := []gotermboard.Line{
		heading(fmt.Sprintf("%d %s", plan.Number, plan.Name)),
		dimLine(fmt.Sprintf("%s · %d open %s name %d %s", held, plan.IssuesNamingPaths, plural(plan.IssuesNamingPaths, "issue", "issues"), plan.Paths, plural(plan.Paths, "path", "paths"))),
		{},
	}
	cell := shared[[2]int{plan.Number, column.Number}]
	switch {
	case column.Number == plan.Number:
		lines = append(lines, dimLine("The column stands on this plan, so its cell is the diagonal. h and l move it."))
	case len(cell) == 0:
		lines = append(lines, dimLine(fmt.Sprintf("%d and %d %s share no path.", plan.Number, column.Number, column.Name)))
	default:
		lines = append(lines, heading(fmt.Sprintf("%d × %d · %d shared %s", plan.Number, column.Number, len(cell), plural(len(cell), "path", "paths"))), dimLine(column.Name))
		for _, path := range cell {
			lines = append(lines, plainLine("  "+path))
		}
	}
	others := slices.DeleteFunc(slices.Clone(read.Plans), func(other api.SharedPathsPlan) bool {
		return other.Number == plan.Number || len(shared[[2]int{plan.Number, other.Number}]) == 0
	})
	slices.SortStableFunc(others, func(a, c api.SharedPathsPlan) int {
		return cmp.Compare(len(shared[[2]int{plan.Number, c.Number}]), len(shared[[2]int{plan.Number, a.Number}]))
	})
	lines = append(lines, gotermboard.Line{}, heading(fmt.Sprintf("Every plan in the cut sharing paths with %d · %d", plan.Number, len(others))))
	if len(others) == 0 {
		return append(lines, dimLine("  none"))
	}
	for _, other := range others {
		paths := shared[[2]int{plan.Number, other.Number}]
		lines = append(lines, gotermboard.Line{
			gotermboard.C(fmt.Sprintf("  %d", other.Number), gotermboard.Cyan),
			gotermboard.C(fmt.Sprintf("  %d %s  ", len(paths), plural(len(paths), "path", "paths")), dimCode),
			gotermboard.C(other.Name, ""),
		})
		for _, path := range paths {
			lines = append(lines, plainLine("      "+path))
		}
	}
	return lines
}

// plansSnapshot is what --json prints, as tui-plans.schema.json describes it.
type plansSnapshot struct {
	SchemaVersion int                  `json:"schema_version"`
	TakenAt       time.Time            `json:"taken_at"`
	Tab           string               `json:"tab"`
	Column        *int                 `json:"column"`
	SharedPaths   api.SharedPaths      `json:"shared_paths"`
	Reads         []gotermboard.Status `json:"reads"`
}

// Snapshot is what --json prints of the tab.
func (b *plansBoard) Snapshot(now time.Time) plansSnapshot {
	read := b.shared.Value()
	read.Plans, read.Pairs = listed(read.Plans), listed(read.Pairs)
	snapshot := plansSnapshot{
		SchemaVersion: plansSchemaVersion, TakenAt: now, Tab: tabPlans, SharedPaths: read,
		Reads: []gotermboard.Status{b.shared.Status(), b.pursuits.Status()},
	}
	if len(read.Plans) > 0 {
		snapshot.Column = &read.Plans[b.columnAt(read)].Number
	}
	return snapshot
}
