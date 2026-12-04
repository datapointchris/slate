package api

import (
	"context"
	"net/http"
)

// RecordRefsInput links each of Refs, with one note and linker for all. A nil
// LinkedBy signs each with the caller.
type RecordRefsInput struct {
	Refs     []string `json:"refs"`
	Note     *string  `json:"note,omitempty"`
	LinkedBy *string  `json:"linked_by,omitempty"`
}

// LinkIssueRefs links refs to an issue. A ref it already carries is left as
// it was, and the answer warns.
func (c *Client) LinkIssueRefs(ctx context.Context, ref string, in RecordRefsInput, zone DayZone) (IssueWritten, error) {
	var written IssueWritten
	if err := c.Send(ctx, http.MethodPost, withQuery(issuePath(ref)+"/refs", zoneQuery(zone)), in, &written); err != nil {
		return IssueWritten{}, err
	}
	return written, nil
}

// LinkInitiativeRefs links refs to an initiative. A ref it already carries
// is left as it was, and the answer warns.
func (c *Client) LinkInitiativeRefs(ctx context.Context, ref string, in RecordRefsInput) (InitiativeWritten, error) {
	var written InitiativeWritten
	if err := c.Send(ctx, http.MethodPost, initiativePath(ref)+"/refs", in, &written); err != nil {
		return InitiativeWritten{}, err
	}
	return written, nil
}

// LinkIdeaRefs links refs to an idea. A ref it already carries is left as it
// was, and the answer warns.
func (c *Client) LinkIdeaRefs(ctx context.Context, ref string, in RecordRefsInput) (IdeaWritten, error) {
	var written IdeaWritten
	if err := c.Send(ctx, http.MethodPost, ideaPath(ref)+"/refs", in, &written); err != nil {
		return IdeaWritten{}, err
	}
	return written, nil
}
