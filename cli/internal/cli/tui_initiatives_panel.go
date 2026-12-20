package cli

import (
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/gotermboard"
	"github.com/datapointchris/gotermboard/chart"

	"github.com/datapointchris/slate/cli/internal/api"
)

// A description in the panel stops here, so what follows it stays on screen. d and enter
// open the whole of it in place.
const (
	panelDescriptionRows = 18
	panelNextRows        = 4
)

func heading(text string) gotermboard.Line {
	return gotermboard.Line{gotermboard.C(text, gotermboard.Bold)}
}

func plainLine(text string) gotermboard.Line {
	return gotermboard.Line{gotermboard.C(text, "")}
}

func dimLine(text string) gotermboard.Line {
	return gotermboard.Line{gotermboard.C(text, dimCode)}
}

// stateCountsCells is stateCountsLine's counts in their colors, without the canceled,
// which the bar leaves out, and without the total.
func stateCountsCells(s api.IssueStateCounts) gotermboard.Line {
	var line gotermboard.Line
	for _, count := range stateCounts(s) {
		if count.name == "canceled" {
			continue
		}
		if len(line) > 0 {
			line = append(line, gotermboard.C(" · ", ""))
		}
		line = append(line, gotermboard.C(strconv.Itoa(count.n)+" "+count.name, count.code))
	}
	return line
}

func closesLines(closes api.BoardCloses, now time.Time) []gotermboard.Line {
	last := "none yet"
	if closes.LastClosedTS != nil {
		last = "last " + ageOf(closes.LastClosedTS, now) + " ago"
	}
	return []gotermboard.Line{
		{gotermboard.C("Closed, last 14 days  ", gotermboard.Bold), gotermboard.C(sparkLine(closes.ByDay), gotermboard.Green)},
		plainLine(fmt.Sprintf("%d in 24h · %d in 7d · %d in 30d · %s", closes.Last24H, closes.Last7D, closes.Last30D, last)),
	}
}

// rollupPanel is a band's or a repo's panel: its issues by state and its closes.
func rollupPanel(label gotermboard.Line, counts api.BoardCounts, now time.Time) []gotermboard.Line {
	lines := []gotermboard.Line{
		label,
		{},
		stateCountsCells(counts.States),
		plainLine(strconv.Itoa(counts.States.Canceled) + " canceled, not on the bar"),
		{},
	}
	return append(lines, closesLines(counts.Closes, now)...)
}

func (b *initiativesBoard) initiativePanel(initiative api.BoardInitiative, long api.BoardInitiativeText, rows cursorRowReads, read api.InitiativeBoard, now time.Time, width int) []gotermboard.Line {
	lines := []gotermboard.Line{
		{gotermboard.C(strconv.Itoa(initiative.Number)+"  ", gotermboard.Bold), gotermboard.C(scoreLine(api.Project[api.ScoreStanding](initiative)), bandCode(string(initiative.EffectiveBand))+gotermboard.Bold)},
		heading(initiative.Name),
	}
	if long.Summary != "" {
		lines = append(lines, plainLine(long.Summary))
	}
	lines = append(lines, gotermboard.Line{}, stateCountsCells(initiative.States))
	if initiative.States.Canceled > 0 {
		lines = append(lines, plainLine(strconv.Itoa(initiative.States.Canceled)+" canceled, not on the bar"))
	}
	if initiative.Status != "active" {
		status := initiative.Status
		if reason := strValue(long.StatusReason); reason != "" {
			status += ": " + reason
		}
		lines = append(lines, gotermboard.Line{gotermboard.C(status, gotermboard.Magenta)})
	}
	if initiative.Claim != nil {
		lines = append(lines, plainLine(claimNote(*initiative.Claim, now)))
	}
	if initiative.PinnedBy != nil {
		lines = append(lines, gotermboard.Line{gotermboard.C("pinned by "+*initiative.PinnedBy, gotermboard.MarkCode)})
	}
	if len(initiative.Repos) > 0 {
		lines = append(lines, dimLine(strings.Join(initiative.Repos, ", ")))
	}
	lines = append(lines, gotermboard.Line{}, heading("Steps"), stepMarksLine(initiative.Steps, api.Strings(initiative.NotPlannedSteps)))
	for _, step := range initiative.Steps {
		line := gotermboard.Line{
			gotermboard.C("✓ "+string(step.Step), gotermboard.Green),
			gotermboard.C("  "+step.Worklog+"  "+localClock(step.EndedTS, now), ""),
		}
		if session := strValue(step.Session); session != "" {
			line = append(line, gotermboard.C("  "+session, dimCode))
		}
		lines = append(lines, line)
	}
	lines = append(lines, gotermboard.Line{})
	lines = append(lines, closesLines(initiative.Closes, now)...)
	progress, held := rows.progress[initiative.Number]
	lines = append(lines, gotermboard.Line{}, heading("Issues in it and completed, its whole life"))
	if held {
		lines = append(lines, burnupLines(&progress.Burnup, width)...)
	} else {
		lines = append(lines, dimLine("reading…"))
	}
	if long.Description != nil {
		lines = append(lines, gotermboard.Line{}, heading("Description"))
		lines = append(lines, b.panelDescription(*long.Description, "d opens the whole of it", width)...)
	}
	lines = append(lines, gotermboard.Line{}, heading("Next"))
	if !held {
		return append(lines, dimLine("reading…"), gotermboard.Line{}, heading("Tokens, its whole life"), dimLine("reading…"))
	}
	for at, row := range api.Project[[]api.QueueRow](progress.Next) {
		if at == panelNextRows {
			break
		}
		lines = append(lines, gotermboard.Line{gotermboard.C(strconv.Itoa(row.Number), gotermboard.Cyan), gotermboard.C("  "+row.Title, "")})
	}
	if len(progress.Next) == 0 {
		lines = append(lines, dimLine("Nothing is next."))
	}
	lines = append(lines, gotermboard.Line{}, heading("Tokens, its whole life"))
	return append(lines, tokenLines(progress.Totals)...)
}

// burnupLines draws an initiative's issues and its completed ones over its life, each
// step drawn square so a jump in scope reads as one.
func burnupLines(answered *[]api.BurnupStep, width int) []gotermboard.Line {
	switch {
	case answered == nil:
		return []gotermboard.Line{dimLine("This API answers no burn-up, so it is older than this CLI.")}
	case len(*answered) == 0:
		return []gotermboard.Line{dimLine("No issues yet.")}
	}
	steps := *answered
	scope := func(step api.BurnupStep) int { return step.Scope }
	completed := func(step api.BurnupStep) int { return step.Completed }
	peak := 0
	for _, step := range steps {
		peak = max(peak, step.Scope)
	}
	burnup := chart.TimeSeries{
		Max:        float64(roundUpTo(peak, burnupValueMarks)),
		ValueLabel: wholeOnly,
		Series: []chart.Series{
			{Name: "issues", Code: "", Points: stepPoints(steps, scope)},
			{Name: "completed", Code: gotermboard.Green, Points: stepPoints(steps, completed)},
		},
	}
	return append(burnup.Lines(width, burnupHeight), burnup.Legend())
}

// burnupHeight is the burn-up's lines in the panel, its time axis included. Its value
// axis then marks quarters, so burnupValueMarks keeps each mark a whole count.
const (
	burnupHeight     = 10
	burnupValueMarks = 4
)

// stepPoints holds each value until the next step, then moves to the next value at the
// same moment.
func stepPoints(steps []api.BurnupStep, value func(api.BurnupStep) int) []chart.Point {
	points := make([]chart.Point, 0, 2*len(steps))
	for at, step := range steps {
		if at > 0 {
			points = append(points, chart.Point{At: step.TS, Value: float64(value(steps[at-1]))})
		}
		points = append(points, chart.Point{At: step.TS, Value: float64(value(step))})
	}
	return points
}

// tokenLines names each kind's amount, and never a total across them.
func tokenLines(totals api.WorkTotals) []gotermboard.Line {
	var lines []gotermboard.Line
	if amounts := totals.Amounts; amounts == nil {
		lines = append(lines, dimLine("None reported."))
	} else {
		for _, kind := range spentKinds(api.AmountsOf(amounts)) {
			lines = append(lines, plainLine(tokenKindWord(kind)+" "+amountDigits(api.AmountsOf(amounts)[kind])))
		}
	}
	return append(lines, plainLine(fmt.Sprintf("%d %s · %d %s",
		totals.WorklogCount, plural(totals.WorklogCount, "worklog", "worklogs"),
		totals.SessionCount, plural(totals.SessionCount, "session", "sessions"))))
}

func (b *initiativesBoard) issuePanel(issue api.BoardIssue, excerpt string, read api.Issue, isRead bool, worklogs []api.Worklog, worked bool, now time.Time, width int) []gotermboard.Line {
	facts := []string{issue.Type, bandCell(string(issue.EffectiveBand), issue.ScoreInheritedFrom)}
	if repos := api.FootprintRepos(api.Footprint(issue.Footprint, issue.Repo, nil)); len(repos) > 0 {
		facts = append(facts, strings.Join(repos, ", "))
	}
	lines := []gotermboard.Line{
		{gotermboard.C(strconv.Itoa(issue.Number)+"  ", gotermboard.Bold), gotermboard.C(boardStateWord(string(issue.State)), issueStateCode(string(issue.State)))},
		plainLine(issue.Title),
		{},
		plainLine(strings.Join(facts, " · ")),
	}
	if read.Initiative != nil {
		lines = append(lines, dimLine(fmt.Sprintf("in %d %s", read.Initiative.Number, read.Initiative.Name)))
	}
	if issue.Holder != nil {
		lines = append(lines, plainLine("held by "+*issue.Holder))
	}
	if read.PinnedBy != nil {
		lines = append(lines, gotermboard.Line{gotermboard.C("pinned by "+*read.PinnedBy, gotermboard.MarkCode)})
	}
	if issue.ClosedTS != nil {
		lines = append(lines, plainLine("closed "+ageOf(issue.ClosedTS, now)+" ago"))
	}
	lines = append(lines, gotermboard.Line{}, heading("Description"))
	if !isRead {
		if excerpt != "" {
			lines = append(lines, plainLine(excerpt))
		}
		lines = append(lines, dimLine("reading…"))
	} else {
		lines = append(lines, b.panelDescription(strValue(read.Description), "d opens the whole of it", width)...)
	}
	lines = append(lines, gotermboard.Line{}, heading("Worklogs"))
	if !worked {
		return append(lines, dimLine("reading…"))
	}
	if len(worklogs) == 0 {
		return append(lines, dimLine("None yet."))
	}
	for _, worklog := range worklogs {
		lines = append(lines, gotermboard.Line{
			gotermboard.C(worklog.Name, gotermboard.Cyan),
			gotermboard.C(fmt.Sprintf("  %s · %s · started %s ago", worklog.State, worklog.Stage, ageOf(&worklog.StartedTS, now)), ""),
		})
		for _, link := range worklog.Links {
			if link.Kind == api.WorklogLinkPullRequest {
				lines = append(lines, plainLine("  PR "+pullRequestName(link.Ref)))
			}
		}
		for _, session := range sessionsIn(worklog) {
			lines = append(lines, dimLine("  session "+session.id))
		}
	}
	return append(lines, gotermboard.Line{}, dimLine("enter lists the sessions and pull requests"))
}

// panelDescription is a description's first rows.
func (b *initiativesBoard) panelDescription(description, more string, width int) []gotermboard.Line {
	if strings.TrimSpace(description) == "" {
		return []gotermboard.Line{dimLine("No description.")}
	}
	lines := b.descriptionLines(description, width)
	if len(lines) <= panelDescriptionRows {
		return lines
	}
	return slices.Concat(lines[:panelDescriptionRows], []gotermboard.Line{dimLine(more)})
}
