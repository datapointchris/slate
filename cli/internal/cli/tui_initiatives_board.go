package cli

import (
	"cmp"
	"context"
	"maps"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	tea "charm.land/bubbletea/v2"
	"github.com/datapointchris/gotermboard"
	"github.com/datapointchris/gotermboard/markdown"

	"github.com/datapointchris/slate/cli/internal/api"
)

// How often the board reads. The poll is cheap by design, and its long text is most of
// what an initiative weighs, so that reads less often. The cursor's row reads again when
// the cursor lands on one it has not read, and otherwise at this pace.
const (
	boardReadEvery     = 15 * time.Second
	boardTextReadEvery = time.Minute
	cursorRowReadEvery = time.Minute
)

// initiativeBoardFields is what the tab reads of the board: every key but those that no frame,
// panel or key of the tab reads.
var initiativeBoardFields = fieldsExcept[api.InitiativeBoard](
	"days", "zone",
	"initiatives.closed_ts", "initiatives.stage", "initiatives.tags", "initiatives.touched_ts",
	"initiatives.claim.directory", "initiatives.claim.ended_by", "initiatives.claim.flow_id", "initiatives.claim.host",
	"initiatives.claim.id", "initiatives.claim.record_number", "initiatives.claim.started_ts", "initiatives.claim.worklog",
	"initiatives.claim.waiting.ended_by",
	"initiatives.issues.benefit_per_week", "initiatives.issues.benefit_unit", "initiatives.issues.cost",
	"initiatives.issues.cost_basis", "initiatives.issues.cost_unit", "initiatives.issues.effective_score",
	"initiatives.issues.placed_score", "initiatives.issues.footprint.joined_by", "initiatives.issues.footprint.joined_ts",
)

// The counts the scopes open at, and how far + and - move each.
const (
	defaultBoardPerBand = 5
	defaultBoardFirst   = 20
	boardPerBandStep    = 1
	boardFirstStep      = 5
)

// What the board shows of the initiatives it read.
type boardScopeKind int

const (
	scopePerBand boardScopeKind = iota
	scopeFirstInList
	scopeEveryInitiative
)

// boardScope is the kind showing and each counted kind's own count. Scopes cut in the
// client because the API's totals and bands need every initiative whatever shows.
type boardScope struct {
	kind    boardScopeKind
	perBand int
	first   int
}

func (s boardScope) label() string {
	switch s.kind {
	case scopeFirstInList:
		return "first " + strconv.Itoa(s.first)
	case scopeEveryInitiative:
		return "all"
	}
	return "first " + strconv.Itoa(s.perBand) + " of each band"
}

// moved is the scope with its count moved by steps, which stops at one step.
func (s boardScope) moved(steps int) boardScope {
	switch s.kind {
	case scopeFirstInList:
		s.first = max(s.first+steps*boardFirstStep, boardFirstStep)
	case scopePerBand:
		s.perBand = max(s.perBand+steps*boardPerBandStep, boardPerBandStep)
	}
	return s
}

// boardSort is one order within a group. A nil compare keeps the order the API lists them
// in, which holds each pinned initiative first.
type boardSort struct {
	label   string
	compare func(a, b *api.BoardInitiative) int
}

var boardSorts = []boardSort{
	{label: "score"},
	{label: "latest close", compare: func(a, b *api.BoardInitiative) int {
		return latestFirst(a.Closes.LastClosedTS, b.Closes.LastClosedTS)
	}},
	{label: "most open", compare: func(a, b *api.BoardInitiative) int { return cmp.Compare(b.OpenCount, a.OpenCount) }},
	{label: "newest", compare: func(a, b *api.BoardInitiative) int { return b.CreatedTS.Compare(a.CreatedTS) }},
	{label: "claimed", compare: claimedFirst},
}

func boardSortLabels() []string {
	labels := make([]string, len(boardSorts))
	for at, sort := range boardSorts {
		labels[at] = sort.label
	}
	return labels
}

// claimedFirst puts a claimed initiative ahead of one nobody holds, then the one with the
// most claimed issues. A claimed issue is running, or waiting where its holder waits on
// someone.
func claimedFirst(a, b *api.BoardInitiative) int {
	held := func(initiative *api.BoardInitiative) int {
		if initiativeHolder(*initiative) != nil {
			return 1
		}
		return 0
	}
	claimedIssues := func(initiative *api.BoardInitiative) int {
		return initiative.States.Running + initiative.States.Waiting
	}
	return cmp.Or(cmp.Compare(held(b), held(a)), cmp.Compare(claimedIssues(b), claimedIssues(a)))
}

func latestFirst(a, b *time.Time) int {
	switch {
	case a == nil && b == nil:
		return 0
	case a == nil:
		return 1
	case b == nil:
		return -1
	}
	return b.Compare(*a)
}

// cursorRowReads is what only the cursor's row reads: an initiative's next issues and
// tokens, and an issue whole with its worklogs. Each is kept once read, so a row returned
// to draws at once.
type cursorRowReads struct {
	progress map[int]api.InitiativeProgress
	issues   map[int]api.Issue
	worklogs map[int][]api.Worklog
}

// The groupings v cycles, in the order it cycles them. The board opens on band
// unless it is told another.
const (
	groupingBand       = "band"
	groupingRepo       = "repo"
	groupingPursuit    = "pursuit"
	groupingTag        = "tag"
	groupingInitiative = "initiative"
)

var initiativeGroupings = []string{groupingBand, groupingRepo, groupingPursuit, groupingTag, groupingInitiative}

// initiativesBoard is the initiatives tab. Its reads run off the program's goroutine and
// touch only their sources, the cursor and readFailure. The keys and Frame run on it.
type initiativesBoard struct {
	client *api.Client
	// reading is what both board reads ask for, which a jump changes on the program's goroutine
	// and a read widens off it.
	reading     atomic.Pointer[boardReading]
	scope       boardScope
	opensAt     string
	sort        int
	described   map[int]bool
	initiatives *gotermboard.Source[api.InitiativeBoard]
	text        *gotermboard.Source[api.InitiativeBoardText]
	cursorRow   *gotermboard.Source[cursorRowReads]
	cursor      atomic.Pointer[string]
	// writer runs the writes the keys start, one at a time across this tab and the queue tab.
	writer *rankAndPinWriter
	// markdown, records, recordsReadAt and places belong to the program's goroutine, with the
	// keys and Frame.
	markdown      *markdown.Renderer
	records       map[int]bool
	recordsReadAt time.Time
	// places is each reorderable row's neighbors as the last frame drew them.
	places map[string]queuePlace
	// readFailure is the board read's last failure, for --once and --json to exit on,
	// since a source keeps only its sentence.
	readFailure error
}

// newInitiativesBoard opens at the grouping it is given, or by band where it is empty. Its keys
// write through writer, which the queue tab holds too.
func newInitiativesBoard(client *api.Client, writer *rankAndPinWriter, status string, scope boardScope, grouping string) *initiativesBoard {
	zone := issueZone()
	b := &initiativesBoard{client: client, writer: writer, scope: scope, opensAt: cmp.Or(grouping, groupingBand), described: map[int]bool{}}
	b.reading.Store(&boardReading{status: status})
	b.markdown = markdown.New(b.colorRecordNumbers)
	b.initiatives = gotermboard.NewSource("initiatives", boardReadEvery, readsAs(tabInitiatives, func(ctx context.Context) (api.InitiativeBoard, string, error) {
		read, err := b.readBoard(ctx, zone)
		b.readFailure = err
		return read, "", err
	}))
	b.text = gotermboard.NewSource("long text", boardTextReadEvery, readsAs(tabInitiatives, func(ctx context.Context) (api.InitiativeBoardText, string, error) {
		read, err := client.ReadInitiativeBoardText(ctx, b.readStatus())
		return read, "", err
	}))
	b.cursorRow = gotermboard.NewSource("cursor's row", cursorRowReadEvery, readsAs(tabInitiatives, func(ctx context.Context) (cursorRowReads, string, error) {
		read, err := b.readCursorRow(ctx, client, zone)
		return read, "", err
	}))
	return b
}

// everyInitiativeStatus is the status that reads every initiative, which a jump widens to.
// Every status reads more than twice the bytes of the active ones, so only a jump widens to
// it. live-board.md holds the measurement.
const everyInitiativeStatus = "all"

// boardReading is what the board reads ask for. Each change stores a new one, so a read
// widening it loses to a jump or a hide that came since.
type boardReading struct {
	// status is the initiatives' status, empty for active.
	status string
	// sought is what the last jump here asked to show, drawn whatever the scope.
	sought *gotermboard.EntityRef
	// widenedFrom is the status Hidden restores, and nil where no jump widened it.
	widenedFrom *string
}

// widened reads every status, and narrows back to this one's on Hidden.
func (r *boardReading) widened() *boardReading {
	from := r.status
	return &boardReading{status: everyInitiativeStatus, sought: r.sought, widenedFrom: &from}
}

// lacksSought says read holds no line naming the sought record, at a status narrower
// than every one.
func (r *boardReading) lacksSought(read api.InitiativeBoard) bool {
	_, held := soughtInitiative(read, r.sought)
	return r.sought != nil && !held && r.status != everyInitiativeStatus
}

func (b *initiativesBoard) readStatus() string {
	if reading := b.reading.Load(); reading != nil {
		return reading.status
	}
	return ""
}

func (b *initiativesBoard) soughtRecord() *gotermboard.EntityRef {
	if reading := b.reading.Load(); reading != nil {
		return reading.sought
	}
	return nil
}

// readBoard reads the board at the reading's status, and every status where the answer lacks
// the sought record. A tab that has not read yet learns that only from this read. Where a jump
// or a hide changes the reading while a read is out, the answer is checked against the new
// one, and read again where its status changed.
func (b *initiativesBoard) readBoard(ctx context.Context, zone api.DayZone) (api.InitiativeBoard, error) {
	ctx = cutTo(ctx, initiativeBoardFields)
	status := b.reading.Load().status
	read, err := b.client.ReadInitiativeBoard(ctx, status, zone)
	for err == nil {
		at := b.reading.Load()
		switch {
		case at.status != status:
			status = at.status
			read, err = b.client.ReadInitiativeBoard(ctx, status, zone)
		case !at.lacksSought(read):
			return read, nil
		case b.reading.CompareAndSwap(at, at.widened()):
			b.text.Force()
		}
	}
	return read, err
}

// EntityKinds is gotermboard.EntityBoard's.
func (b *initiativesBoard) EntityKinds() []string {
	return []string{entityKindInitiative, entityKindIssue}
}

// ShowEntity is gotermboard.EntityBoard's. Where the last read lacks the record, the reads widen
// to every status at once, so a jump to a completed initiative lands on its row.
func (b *initiativesBoard) ShowEntity(ref gotermboard.EntityRef) bool {
	at := b.reading.Load()
	next := &boardReading{status: at.status, sought: &ref, widenedFrom: at.widenedFrom}
	if !b.initiatives.Status().ReadAt.IsZero() && next.lacksSought(b.initiatives.Value()) {
		next = next.widened()
	}
	b.reading.Store(next)
	return false
}

// Hidden is gotermboard.HidingBoard's. The sought record goes back under the scope, and a
// widened status narrows to the one it widened from, read as the tab returns.
func (b *initiativesBoard) Hidden() {
	at := b.reading.Load()
	if at.widenedFrom == nil {
		b.reading.Store(&boardReading{status: at.status})
		return
	}
	b.reading.Store(&boardReading{status: *at.widenedFrom})
	b.initiatives.Force()
	b.text.Force()
}

// soughtInitiative is the initiative in read that ref names, or that holds the issue ref names.
func soughtInitiative(read api.InitiativeBoard, ref *gotermboard.EntityRef) (int, bool) {
	if number, ok := soughtNumber(ref, entityKindInitiative); ok {
		return number, slices.ContainsFunc(read.Initiatives, func(initiative api.BoardInitiative) bool { return initiative.Number == number })
	}
	if number, ok := soughtNumber(ref, entityKindIssue); ok {
		for _, initiative := range read.Initiatives {
			if slices.ContainsFunc(initiative.Issues, func(issue api.BoardIssue) bool { return issue.Number == number }) {
				return initiative.Number, true
			}
		}
	}
	return 0, false
}

// Sources is gotermboard.Board's.
func (b *initiativesBoard) Sources() []gotermboard.Refresher {
	return []gotermboard.Refresher{b.initiatives, b.text, b.cursorRow}
}

// Groupings is gotermboard.Board's. They start at the one the board opens on, so the
// model's first is that one, and v cycles on from it.
func (b *initiativesBoard) Groupings() []string {
	at := max(slices.Index(initiativeGroupings, b.opensAt), 0)
	return slices.Concat(initiativeGroupings[at:], initiativeGroupings[:at])
}

// CursorOn is gotermboard.CursorBoard's. The read waits for the next tick, so holding a
// key down reads only the row it stops on.
func (b *initiativesBoard) CursorOn(key string) {
	b.cursor.Store(&key)
	if !b.cursorRow.Value().holds(key) {
		b.cursorRow.Force()
	}
}

func (r cursorRowReads) holds(key string) bool {
	if number, ok := numberFromKey(key, initiativeKeyPrefix); ok {
		_, held := r.progress[number]
		return held
	}
	if number, ok := numberFromKey(key, issueKeyPrefix); ok {
		_, held := r.worklogs[number]
		return held
	}
	return true
}

// readCursorRow reads what the row under the cursor shows beyond the poll, keeping the
// rows already read. A window ending at the read leaves out the closes a board already
// has counts of, which are most of what a progress read weighs.
func (b *initiativesBoard) readCursorRow(ctx context.Context, client *api.Client, zone api.DayZone) (cursorRowReads, error) {
	held := b.cursorRow.Value()
	next := cursorRowReads{progress: maps.Clone(held.progress), issues: maps.Clone(held.issues), worklogs: maps.Clone(held.worklogs)}
	if next.progress == nil {
		next.progress, next.issues, next.worklogs = map[int]api.InitiativeProgress{}, map[int]api.Issue{}, map[int][]api.Worklog{}
	}
	key := ""
	if at := b.cursor.Load(); at != nil {
		key = *at
	}
	if number, ok := numberFromKey(key, initiativeKeyPrefix); ok {
		window := api.Window{Since: time.Now()}
		progress, err := client.ListInitiativesProgress(ctx, []string{strconv.Itoa(number)}, window, zone)
		if err != nil {
			return held, err
		}
		if len(progress) > 0 {
			next.progress[number] = progress[0]
		}
	}
	if number, ok := numberFromKey(key, issueKeyPrefix); ok {
		issue, err := client.GetIssue(ctx, strconv.Itoa(number), zone, nil)
		if err != nil {
			return held, err
		}
		worklogs, err := client.ListWorklogs(ctx, api.WorklogFilter{Record: strconv.Itoa(number), State: "all"}, nil)
		if err != nil {
			return held, err
		}
		next.issues[number], next.worklogs[number] = api.Project[api.Issue](issue), worklogs
	}
	return next, nil
}

// readOnce is every read a printed frame draws from, the cursor's row last because the
// first read says which row that is.
func (b *initiativesBoard) readOnce(ctx context.Context) error {
	gotermboard.RefreshAll(ctx, b.initiatives, b.text)
	if b.readFailure != nil {
		return b.readFailure
	}
	opening := b.openingKey(b.initiatives.Value(), b.opensAt)
	b.cursor.Store(&opening)
	b.cursorRow.Refresh(ctx)
	return nil
}

// boardBand is one band the board draws: the pinned initiatives, or the others whose effective
// score is in one band.
type boardBand struct {
	api.BoardRollup
	pinned      bool
	band        string
	pinnedApart bool
}

// boardBands is the bands fastest payback first, the pinned ahead of them.
func boardBands(read api.InitiativeBoard) []boardBand {
	bands := make([]boardBand, 0, len(read.Bands)+1)
	bands = append(bands, boardBand{BoardRollup: read.Pinned, pinned: true, pinnedApart: true})
	for _, band := range read.Bands {
		bands = append(bands, boardBand{BoardRollup: api.Project[api.BoardRollup](band), band: string(band.Band), pinnedApart: true})
	}
	return bands
}

func (t boardBand) holds(initiative api.BoardInitiative) bool {
	pinned := t.pinnedApart && initiative.PinnedTS != nil
	return pinned == t.pinned && (t.pinned || bandCell(string(initiative.EffectiveBand), nil) == t.band)
}

func (t boardBand) name() string {
	if t.pinned {
		return "pinned"
	}
	return t.band
}

func (t boardBand) key() string {
	if t.pinned {
		return "band:pinned"
	}
	return "band:" + t.band
}

func (t boardBand) code() string {
	if t.pinned {
		return gotermboard.MarkCode
	}
	return bandCode(t.band)
}

// bandAt is the place in bands of the one an initiative draws in.
func bandAt(bands []boardBand, initiative api.BoardInitiative) int {
	return slices.IndexFunc(bands, func(band boardBand) bool { return band.holds(initiative) })
}

// orderedAndShown is the initiatives in the order the sort leaves them, and the numbers
// the scope shows. Grouped by band, the sort orders each band. Every other grouping draws
// no bands, so the sort orders the whole list, and each group keeps that order.
func (b *initiativesBoard) orderedAndShown(read api.InitiativeBoard, grouping string) ([]api.BoardInitiative, map[int]bool) {
	ordered := slices.Clone(read.Initiatives)
	bands := boardBands(read)
	if compare := boardSorts[b.sort].compare; compare != nil {
		byBand := cmp.Or(grouping, groupingBand) == groupingBand
		slices.SortStableFunc(ordered, func(x, y api.BoardInitiative) int {
			if !byBand {
				return compare(&x, &y)
			}
			return cmp.Or(cmp.Compare(bandAt(bands, x), bandAt(bands, y)), compare(&x, &y))
		})
	}
	shown := make(map[int]bool, len(ordered))
	seen := map[int]int{}
	for at, initiative := range ordered {
		switch b.scope.kind {
		case scopePerBand:
			band := bandAt(bands, initiative)
			shown[initiative.Number] = seen[band] < b.scope.perBand
			seen[band]++
		case scopeFirstInList:
			shown[initiative.Number] = at < b.scope.first
		case scopeEveryInitiative:
			shown[initiative.Number] = true
		}
	}
	// Where the scope hides a group, gotermboard's seek finds no line in it.
	if number, held := soughtInitiative(read, b.soughtRecord()); held {
		shown[number] = true
	}
	return ordered, shown
}

// openingKey is the first initiative showing: in the bands' order where the board is
// grouped by band, and in the sort's order otherwise.
func (b *initiativesBoard) openingKey(read api.InitiativeBoard, grouping string) string {
	ordered, shown := b.orderedAndShown(read, grouping)
	if cmp.Or(grouping, groupingBand) != groupingBand {
		for _, initiative := range ordered {
			if shown[initiative.Number] {
				return initiativeKey(initiative.Number)
			}
		}
		return ""
	}
	for _, tier := range boardBands(read) {
		for _, initiative := range ordered {
			if tier.holds(initiative) && shown[initiative.Number] {
				return initiativeKey(initiative.Number)
			}
		}
	}
	return ""
}

// Actions is gotermboard.Keyed's.
func (b *initiativesBoard) Actions() []gotermboard.Action {
	scoped := func(kind boardScopeKind) func(*gotermboard.Model) tea.Cmd {
		return func(m *gotermboard.Model) tea.Cmd {
			b.scope.kind = kind
			m.Rebuild()
			return nil
		}
	}
	counted := func(steps int) func(*gotermboard.Model) tea.Cmd {
		return func(m *gotermboard.Model) tea.Cmd {
			b.scope = b.scope.moved(steps)
			m.Rebuild()
			return nil
		}
	}
	hasCount := func(*gotermboard.Model) bool { return b.scope.kind != scopeEveryInitiative }
	return []gotermboard.Action{
		{Keys: []string{"1"}, Label: "show the first of each band", Footer: "1/2/3 scope", Run: scoped(scopePerBand)},
		{Keys: []string{"2"}, Label: "show the first in list order", Run: scoped(scopeFirstInList)},
		{Keys: []string{"3"}, Label: "show every initiative", Run: scoped(scopeEveryInitiative)},
		{Keys: []string{"+", "="}, Label: "show more of them", Footer: "+/- count", Run: counted(1), Applies: hasCount},
		{Keys: []string{"-"}, Label: "show fewer of them", Run: counted(-1), Applies: hasCount},
		{
			Keys: []string{"d"}, Label: "read the row's description, full screen where it runs past the screen", Footer: "d description",
			Run: func(m *gotermboard.Model) tea.Cmd {
				_, number, _, ok := b.recordAt(m.Cursor())
				if !ok || b.readTallDescription(m, number) {
					return nil
				}
				b.described[number] = !b.described[number]
				m.Rebuild()
				m.Reveal()
				return nil
			},
			Applies: b.onRecord,
		},
		{
			Keys: []string{"s"}, Label: "cycle the sort within a group", Footer: "s sort",
			Run: func(m *gotermboard.Model) tea.Cmd {
				b.sort = (b.sort + 1) % len(boardSorts)
				m.Rebuild()
				return nil
			},
		},
		{
			Keys: []string{"enter"}, Label: "fold a group or open a row, and open a pull request in prs", Footer: "enter open",
			Run: func(m *gotermboard.Model) tea.Cmd {
				if link, ok := pullRequestAt(m.Cursor()); ok {
					return gotermboard.GoTo(prsOnPullRequest.Name, gotermboard.EntityRef{Kind: entityKindPullRequest, ID: link})
				}
				return m.Toggle()
			},
		},
		{Keys: []string{"o"}, Label: "open the pull request in the browser", Footer: "o browser", Run: b.openInBrowser, Applies: onPullRequest},
		{Keys: []string{"M"}, Label: "move the issue to another initiative", Footer: "M move", Run: b.move, Applies: b.onIssue},
		{Keys: []string{"C"}, Label: "open a Claude session on the row, after a note for it", Footer: "C claude", Run: b.claude, Applies: b.onRecord},
		{Keys: []string{"P"}, Label: "pin the row at the top of slate next, or unpin it", Footer: "P pin", Run: b.pin, Applies: b.onRecord},
		{Keys: []string{"<"}, Label: "move the row ahead of the one above it in the queue", Footer: "</> reorder", Run: b.reorder(-1), Applies: b.reorderable},
		{Keys: []string{">"}, Label: "move the row behind the one below it in the queue", Run: b.reorder(1), Applies: b.reorderable},
	}
}

// initiativesSnapshot is what --json prints: every read the frame is drawn from, and what
// the scope and the sort make of them.
type initiativesSnapshot struct {
	Tab       string                  `json:"tab"`
	Status    string                  `json:"status"`
	Scope     string                  `json:"scope"`
	Sort      string                  `json:"sort"`
	Grouping  string                  `json:"grouping"`
	Shown     []int                   `json:"shown"`
	Reads     []gotermboard.Status    `json:"reads"`
	Board     api.InitiativeBoard     `json:"board"`
	Text      api.InitiativeBoardText `json:"text"`
	CursorRow *api.InitiativeProgress `json:"cursor_row"`
}

// Snapshot is what --json prints of the tab.
func (b *initiativesBoard) Snapshot(time.Time) initiativesSnapshot {
	read := b.initiatives.Value()
	ordered, shown := b.orderedAndShown(read, b.opensAt)
	numbers := []int{}
	for _, initiative := range ordered {
		if shown[initiative.Number] {
			numbers = append(numbers, initiative.Number)
		}
	}
	snapshot := initiativesSnapshot{
		Tab: tabInitiatives, Status: cmp.Or(b.readStatus(), "active"), Scope: b.scope.label(), Sort: boardSorts[b.sort].label,
		Grouping: b.opensAt, Shown: numbers, Board: read, Text: b.text.Value(),
		Reads: []gotermboard.Status{b.initiatives.Status(), b.text.Status(), b.cursorRow.Status()},
	}
	if number, ok := numberFromKey(b.openingKey(read, b.opensAt), initiativeKeyPrefix); ok {
		if progress, held := b.cursorRow.Value().progress[number]; held {
			snapshot.CursorRow = &progress
		}
	}
	return snapshot
}

// The keys of the rows a read follows.
const (
	initiativeKeyPrefix = "initiative:"
	issueKeyPrefix      = "issue:"
)

func initiativeKey(number int) string { return initiativeKeyPrefix + strconv.Itoa(number) }

func issueKey(number int) string { return issueKeyPrefix + strconv.Itoa(number) }

// placedUnder is what every key under one drawing of an initiative ends in, where a
// grouping draws it more than once: once for each repo its issues name, pursuit it
// is in or tag it carries. It holds no colon, which a pull request's key reads past.
func placedUnder(group string) string { return "@" + group }

// numberFromKey is the record a key names, whatever group it sits under.
func numberFromKey(key, prefix string) (int, bool) {
	text, found := strings.CutPrefix(key, prefix)
	if !found {
		return 0, false
	}
	text, _, _ = strings.Cut(text, "@")
	number, err := strconv.Atoi(text)
	return number, err == nil
}

// recordAt is the initiative or issue a key names, with its title, from the last read.
func (b *initiativesBoard) recordAt(key string) (kind string, number int, title string, ok bool) {
	read := b.initiatives.Value()
	if number, ok := numberFromKey(key, initiativeKeyPrefix); ok {
		for _, initiative := range read.Initiatives {
			if initiative.Number == number {
				return "initiative", number, initiative.Name, true
			}
		}
	}
	if issue, ok := b.issueAt(key); ok {
		return "issue", issue.Number, issue.Title, true
	}
	return "", 0, "", false
}

// issueAt is the issue a key names, from the last read.
func (b *initiativesBoard) issueAt(key string) (api.BoardIssue, bool) {
	number, ok := numberFromKey(key, issueKeyPrefix)
	if !ok {
		return api.BoardIssue{}, false
	}
	for _, initiative := range b.initiatives.Value().Initiatives {
		for _, issue := range initiative.Issues {
			if issue.Number == number {
				return issue, true
			}
		}
	}
	return api.BoardIssue{}, false
}

func (b *initiativesBoard) onRecord(m *gotermboard.Model) bool {
	_, _, _, ok := b.recordAt(m.Cursor())
	return ok
}

func (b *initiativesBoard) onIssue(m *gotermboard.Model) bool {
	_, ok := b.issueAt(m.Cursor())
	return ok
}
