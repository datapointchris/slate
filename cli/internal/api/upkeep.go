package api

import (
	"context"
	"fmt"
	"net/http"
	"net/url"
	"time"
)

// UpkeepPass is one reading of the change feed between two cursors, and how it
// ended. State is open, finished or abandoned. Writes counts the writes stamped
// with it, and Owed the findings it carries unsettled.
type UpkeepPass struct {
	ID            int        `json:"id"`
	State         string     `json:"state"`
	OpenedBy      string     `json:"opened_by"`
	OpenedSession *string    `json:"opened_session"`
	OpenedTS      time.Time  `json:"opened_ts"`
	LeaseUntilTS  time.Time  `json:"lease_until_ts"`
	Epoch         int        `json:"epoch"`
	FromCursor    string     `json:"from_cursor"`
	ToCursor      string     `json:"to_cursor"`
	Restored      bool       `json:"restored"`
	EndedTS       *time.Time `json:"ended_ts"`
	EndedBy       *string    `json:"ended_by"`
	UndoneTS      *time.Time `json:"undone_ts"`
	UndoneBy      *string    `json:"undone_by"`
	Writes        int        `json:"writes"`
	Owed          int        `json:"owed"`
}

// UpkeepFinding is one thing slate computed for an agent to judge. Kind is
// overlap, duplicate, missing_edge, cluster or due, and State owed, written
// or left. Numbers names every record it is about.
type UpkeepFinding struct {
	ID          int            `json:"id"`
	Key         string         `json:"key"`
	Kind        string         `json:"kind"`
	Numbers     []int          `json:"numbers"`
	Summary     string         `json:"summary"`
	Detail      map[string]any `json:"detail"`
	State       string         `json:"state"`
	FoundPass   int            `json:"found_pass"`
	BriefedPass int            `json:"briefed_pass"`
	SettledPass *int           `json:"settled_pass"`
	SettledTS   *time.Time     `json:"settled_ts"`
	Note        *string        `json:"note"`
}

// ChangedRecord is every change a brief read on one record, Number nil for
// rows that reach none.
type ChangedRecord struct {
	Number     *int     `json:"number"`
	Kind       *string  `json:"kind"`
	Title      *string  `json:"title"`
	Filed      bool     `json:"filed"`
	Tables     []string `json:"tables"`
	Operations []string `json:"operations"`
	Fields     []string `json:"fields"`
	Writers    []string `json:"writers"`
	Rows       int      `json:"rows"`
}

// HeldField is a field that a person, or an undo, wrote after a pass wrote it.
// No pass writes it again.
type HeldField struct {
	Number    int       `json:"number"`
	Table     string    `json:"table"`
	Field     string    `json:"field"`
	WrittenBy string    `json:"written_by"`
	WrittenTS time.Time `json:"written_ts"`
	ByUndo    bool      `json:"by_undo"`
}

// HeldRecord is a record held by another holder's live claim. Where the claim
// is on a plan that holds the record, Through names that plan's initiative.
type HeldRecord struct {
	Number    int       `json:"number"`
	Holder    string    `json:"holder"`
	ExpiresTS time.Time `json:"expires_ts"`
	Through   *int      `json:"through"`
}

// UnscoredSlot is a slot with no benefit judged, for the agent to judge.
// ListedBecause is changed where a change since the last pass touched it,
// claim_ended where a claim stopped holding it since the last pass opened, and
// asked where the runner asked for more with --unscored. Judged turns true
// once a benefit is written.
type UnscoredSlot struct {
	Number        int     `json:"number"`
	Kind          string  `json:"kind"`
	Title         *string `json:"title"`
	ListedBecause string  `json:"listed_because"`
	Judged        bool    `json:"judged"`
}

// UpkeepBrief is what an agent reads to run a pass: the changes since the last
// finished pass, the findings owed from before it, the ones found now in the
// order of their kinds, what a person or a claim holds, and each unscored slot
// to judge a benefit for, per week in CostUnit.
type UpkeepBrief struct {
	UpkeepPass          UpkeepPass      `json:"upkeep_pass"`
	ChangesRead         int             `json:"changes_read"`
	Changes             []ChangedRecord `json:"changes"`
	Owed                []UpkeepFinding `json:"owed"`
	Findings            []UpkeepFinding `json:"findings"`
	HeldByPerson        []HeldField     `json:"held_by_person"`
	HeldByClaim         []HeldRecord    `json:"held_by_claim"`
	Unscored            []UnscoredSlot  `json:"unscored"`
	CostUnit            string          `json:"cost_unit"`
	WatermarkAgeSeconds float64         `json:"watermark_age_seconds"`
	MoreWaiting         int             `json:"more_waiting"`
}

// UpkeepPending is what a pass would act on now. Waiting is true when an agent
// has a brief to read and no pass is open under a live lease. ClaimsEnded
// counts each unscored slot whose claim stopped holding it since the last
// finished pass opened, so that pass may have been refused its judgment. Unscored and
// Rescorings leave Waiting alone. Unscored counts the open slots with no
// benefit judged in the cost unit in force. Rescorings counts the benefits
// judged and weights files applied since the last pass, which a pass finished
// with no agent places.
type UpkeepPending struct {
	Waiting             bool        `json:"waiting"`
	Changes             int         `json:"changes"`
	Filings             int         `json:"filings"`
	Due                 int         `json:"due"`
	ClaimsEnded         int         `json:"claims_ended"`
	Unscored            int         `json:"unscored"`
	Rescorings          int         `json:"rescorings"`
	DueReadTS           *time.Time  `json:"due_read_ts"`
	DueEveryHours       float64     `json:"due_every_hours"`
	OpenPass            *UpkeepPass `json:"open_pass"`
	FromCursor          string      `json:"from_cursor"`
	WatermarkAgeSeconds float64     `json:"watermark_age_seconds"`
}

// UpkeepPassOpened is the answer to opening a pass: its brief.
type UpkeepPassOpened struct {
	Brief UpkeepBrief `json:"brief"`
	WriteEffects
}

// UpkeepWrite is one write stamped with a pass.
type UpkeepWrite struct {
	Number    *int      `json:"number"`
	Table     string    `json:"table"`
	Operation string    `json:"operation"`
	Fields    []string  `json:"fields"`
	ChangedTS time.Time `json:"changed_ts"`
}

// UpkeepLine is one line of a finished pass's notification.
type UpkeepLine struct {
	Label string `json:"label"`
	Text  string `json:"text"`
}

// PlacedSlot is a record a finish placed at a new effective score. PlacedFrom
// is nil where it had none, and PlacedAt where it lost its score.
type PlacedSlot struct {
	Number     int      `json:"number"`
	PlacedFrom *float64 `json:"placed_from"`
	PlacedAt   *float64 `json:"placed_at"`
}

// UpkeepSummary is what a pass wrote, placed and settled, and the command
// undoing it. The undo leaves placements to the next finish.
type UpkeepSummary struct {
	UpkeepPass  UpkeepPass      `json:"upkeep_pass"`
	ChangesRead int             `json:"changes_read"`
	Writes      []UpkeepWrite   `json:"writes"`
	Placed      []PlacedSlot    `json:"placed"`
	Written     []UpkeepFinding `json:"written"`
	Left        []UpkeepFinding `json:"left"`
	Owed        []UpkeepFinding `json:"owed"`
	Lines       []UpkeepLine    `json:"lines"`
	Undo        string          `json:"undo"`
}

// UpkeepPassFinished is the answer to finishing a pass.
type UpkeepPassFinished struct {
	Summary UpkeepSummary `json:"summary"`
	WriteEffects
}

// UpkeepPassShown is one pass with every finding it found, carried or settled.
type UpkeepPassShown struct {
	Summary  UpkeepSummary   `json:"summary"`
	Findings []UpkeepFinding `json:"findings"`
}

// UpkeepPassRenewed is the answer to renewing a pass's lease.
type UpkeepPassRenewed struct {
	UpkeepPass UpkeepPass `json:"upkeep_pass"`
	WriteEffects
}

type upkeepLeaveInput struct {
	Findings []int   `json:"findings"`
	Note     *string `json:"note,omitempty"`
}

// UpkeepFindingsLeft is the answer to leaving findings as they are.
type UpkeepFindingsLeft struct {
	Left []UpkeepFinding `json:"left"`
	WriteEffects
}

// UndoneField is one field an undo reached. Outcome is written_back,
// moved_since where the field changed after the pass, or no_undo.
type UndoneField struct {
	Number      *int   `json:"number"`
	Table       string `json:"table"`
	RecordID    string `json:"record_id"`
	Field       string `json:"field"`
	Outcome     string `json:"outcome"`
	PassValue   any    `json:"pass_value"`
	ValueNow    any    `json:"value_now"`
	WrittenBack any    `json:"written_back"`
}

// UpkeepPassUndone is the answer to undoing a pass.
type UpkeepPassUndone struct {
	UpkeepPass UpkeepPass    `json:"upkeep_pass"`
	Fields     []UndoneField `json:"fields"`
	WriteEffects
}

func upkeepPassPath(pass int, verb string) string {
	if verb == "" {
		return fmt.Sprintf("/upkeep/passes/%d", pass)
	}
	return fmt.Sprintf("/upkeep/passes/%d/%s", pass, verb)
}

// GetUpkeepPending reads what a pass would act on now.
func (c *Client) GetUpkeepPending(ctx context.Context, zone DayZone) (UpkeepPending, error) {
	var pending UpkeepPending
	err := c.get(ctx, withQuery("/upkeep/pending", zoneQuery(zone)), &pending)
	return pending, err
}

type upkeepRunInput struct {
	Unscored int `json:"unscored"`
}

// OpenUpkeepPass opens the one pass and answers its brief. unscored asks the
// brief for up to that many unscored slots past those a change touched, head
// of today's order first. At 0 the request sends no body.
func (c *Client) OpenUpkeepPass(ctx context.Context, zone DayZone, unscored int) (UpkeepPassOpened, error) {
	var body any
	if unscored > 0 {
		body = upkeepRunInput{Unscored: unscored}
	}
	var opened UpkeepPassOpened
	err := c.send(ctx, http.MethodPost, withQuery("/upkeep/passes", zoneQuery(zone)), body, &opened)
	return opened, err
}

// GetUpkeepBrief reads an open pass's brief again.
func (c *Client) GetUpkeepBrief(ctx context.Context, pass int, zone DayZone) (UpkeepBrief, error) {
	var brief UpkeepBrief
	err := c.get(ctx, withQuery(upkeepPassPath(pass, "brief"), zoneQuery(zone)), &brief)
	return brief, err
}

// LeaveUpkeepFindings settles each finding as judged and left, with its note.
func (c *Client) LeaveUpkeepFindings(ctx context.Context, pass int, findings []int, note *string) (UpkeepFindingsLeft, error) {
	var left UpkeepFindingsLeft
	err := c.send(ctx, http.MethodPost, upkeepPassPath(pass, "leave"), upkeepLeaveInput{Findings: findings, Note: note}, &left)
	return left, err
}

// RenewUpkeepPass moves the pass's lease on.
func (c *Client) RenewUpkeepPass(ctx context.Context, pass int) (UpkeepPassRenewed, error) {
	var renewed UpkeepPassRenewed
	err := c.send(ctx, http.MethodPost, upkeepPassPath(pass, "renew"), nil, &renewed)
	return renewed, err
}

// FinishUpkeepPass ends the pass and moves the cursor to its end.
func (c *Client) FinishUpkeepPass(ctx context.Context, pass int) (UpkeepPassFinished, error) {
	var finished UpkeepPassFinished
	err := c.send(ctx, http.MethodPost, upkeepPassPath(pass, "finish"), nil, &finished)
	return finished, err
}

// UndoUpkeepPass writes back each value that the pass wrote, where the field
// still holds it.
func (c *Client) UndoUpkeepPass(ctx context.Context, pass int) (UpkeepPassUndone, error) {
	var undone UpkeepPassUndone
	err := c.send(ctx, http.MethodPost, upkeepPassPath(pass, "undo"), nil, &undone)
	return undone, err
}

// GetUpkeepPass reads one pass with its findings.
func (c *Client) GetUpkeepPass(ctx context.Context, pass int) (UpkeepPassShown, error) {
	var shown UpkeepPassShown
	err := c.get(ctx, upkeepPassPath(pass, ""), &shown)
	return shown, err
}

// ListUpkeepPasses lists the newest passes first.
func (c *Client) ListUpkeepPasses(ctx context.Context, limit *int) ([]UpkeepPass, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var passes []UpkeepPass
	err := c.get(ctx, withQuery("/upkeep/passes", query), &passes)
	return passes, err
}

type initiativeFoldInput struct {
	Into   string  `json:"into"`
	Holder *string `json:"holder,omitempty"`
}

// FoldInitiative folds the initiative ref names into the one into names, and
// answers the target.
func (c *Client) FoldInitiative(ctx context.Context, ref, into string, holder *string) (InitiativeWritten, error) {
	var written InitiativeWritten
	path := "/initiatives/" + url.PathEscape(ref) + "/fold"
	err := c.send(ctx, http.MethodPost, path, initiativeFoldInput{Into: into, Holder: holder}, &written)
	return written, err
}
