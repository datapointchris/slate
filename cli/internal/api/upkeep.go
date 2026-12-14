package api

import (
	"context"
	"fmt"
	"net/http"
	"net/url"

	slateclient "github.com/datapointchris/slate/client"
)

// UpkeepPass is one reading of the change feed between two cursors, and how it ended.
type UpkeepPass = slateclient.UpkeepPassRead

type upkeepLeaveInput struct {
	Findings []int   `json:"findings"`
	Note     *string `json:"note,omitempty"`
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
	err := c.Get(ctx, withQuery("/upkeep/pending", zoneQuery(zone)), &pending)
	return pending, err
}

// UpkeepBacklogs is how many more records each backlog of a pass lists past
// those a change touched, head of today's order first: unscored slots, issues
// naming no paths, and issues in no initiative reaching no pursuit.
type UpkeepBacklogs struct {
	Unscored    int `json:"unscored,omitempty"`
	Pathless    int `json:"pathless,omitempty"`
	Pursuitless int `json:"pursuitless,omitempty"`
}

// OpenUpkeepPass opens the one pass and answers its brief, with each backlog
// listing as many more records as asked. Asking for none sends no body.
func (c *Client) OpenUpkeepPass(ctx context.Context, zone DayZone, asked UpkeepBacklogs) (UpkeepPassOpened, error) {
	var body any
	if asked != (UpkeepBacklogs{}) {
		body = asked
	}
	var opened UpkeepPassOpened
	err := c.Send(ctx, http.MethodPost, withQuery("/upkeep/passes", zoneQuery(zone)), body, &opened)
	return opened, err
}

// GetUpkeepBrief reads an open pass's brief again.
func (c *Client) GetUpkeepBrief(ctx context.Context, pass int, zone DayZone) (UpkeepBrief, error) {
	var brief UpkeepBrief
	err := c.Get(ctx, withQuery(upkeepPassPath(pass, "brief"), zoneQuery(zone)), &brief)
	return brief, err
}

// LeaveUpkeepFindings settles each finding as judged and left, with its note.
func (c *Client) LeaveUpkeepFindings(ctx context.Context, pass int, findings []int, note *string) (UpkeepFindingsLeft, error) {
	var left UpkeepFindingsLeft
	err := c.Send(ctx, http.MethodPost, upkeepPassPath(pass, "leave"), upkeepLeaveInput{Findings: findings, Note: note}, &left)
	return left, err
}

// RenewUpkeepPass moves the pass's lease on.
func (c *Client) RenewUpkeepPass(ctx context.Context, pass int) (UpkeepPassRenewed, error) {
	var renewed UpkeepPassRenewed
	err := c.Send(ctx, http.MethodPost, upkeepPassPath(pass, "renew"), nil, &renewed)
	return renewed, err
}

// FinishUpkeepPass ends the pass and moves the cursor to its end.
func (c *Client) FinishUpkeepPass(ctx context.Context, pass int) (UpkeepPassFinished, error) {
	var finished UpkeepPassFinished
	err := c.Send(ctx, http.MethodPost, upkeepPassPath(pass, "finish"), nil, &finished)
	return finished, err
}

// UndoUpkeepPass writes back each value that the pass wrote, where the field
// still holds it.
func (c *Client) UndoUpkeepPass(ctx context.Context, pass int) (UpkeepPassUndone, error) {
	var undone UpkeepPassUndone
	err := c.Send(ctx, http.MethodPost, upkeepPassPath(pass, "undo"), nil, &undone)
	return undone, err
}

// GetUpkeepPass reads one pass with its findings.
func (c *Client) GetUpkeepPass(ctx context.Context, pass int) (UpkeepPassShown, error) {
	var shown UpkeepPassShown
	err := c.Get(ctx, upkeepPassPath(pass, ""), &shown)
	return shown, err
}

// ListUpkeepPasses lists the newest passes first.
func (c *Client) ListUpkeepPasses(ctx context.Context, limit *int) ([]UpkeepPass, error) {
	query := url.Values{}
	applyLimit(query, limit)
	var passes []UpkeepPass
	err := c.Get(ctx, withQuery("/upkeep/passes", query), &passes)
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
	err := c.Send(ctx, http.MethodPost, path, initiativeFoldInput{Into: into, Holder: holder}, &written)
	return written, err
}
