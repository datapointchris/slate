package cli

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/gotermboard"

	"github.com/datapointchris/slate/cli/internal/api"
)

const tabForecast = "forecast"

// forecastSchemaVersion versions what --json prints, whose shape tui-forecast.schema.json describes.
const forecastSchemaVersion = 1

// forecastReadEvery paces the forecast, a Monte Carlo whose dates move only as work closes.
const forecastReadEvery = 5 * time.Minute

// errForecastsUnanswered is an API older than the forecast, which answers its route as no route.
var errForecastsUnanswered = errors.New("this API answers no forecast, so it is older than this CLI")

var forecastColumns = []gotermboard.Column{
	{Title: "#", Right: true},
	{Title: "SLOT"},
	{Title: "TITLE", Max: 52},
	{Title: "LEFT", Right: true},
	{Title: "AHEAD", Right: true},
	{Title: "P50 FINISH"},
	{Title: "P85 FINISH"},
	{Title: scoreSparkTitle},
}

// undatedSentences says in full why a slot has no date, keyed by the API's undated reason.
var undatedSentences = map[string]string{
	"too_little_history": "its lane has too few whole weeks of closes to draw from",
	"no_finish":          "its lane's arrivals outrun its closes, so the work ahead never runs out",
	"unpriced_ahead":     "a slot at or ahead of it has no cost to price",
	"beyond_horizon":     "the runs that finish it take longer than the horizon",
}

// forecastBoard is the forecast tab: when each lane's open slots finish, in the order, with the
// reason beside each undated one and each slot's score by day. Its reads run off the program's
// goroutine and touch only their sources and failure.
type forecastBoard struct {
	forecast        *gotermboard.Source[api.Forecast]
	sparks          *placedScoreSparks
	forecastFailure error
}

func newForecastBoard(client *api.Client) *forecastBoard {
	b := &forecastBoard{sparks: newPlacedScoreSparks(client)}
	b.forecast = gotermboard.NewSource("forecast", forecastReadEvery, func(ctx context.Context) (api.Forecast, string, error) {
		read, err := client.GetForecast(ctx, api.ForecastFilter{}, issueZone())
		if noRouteFor(err) {
			err = errForecastsUnanswered
		}
		b.forecastFailure = err
		return read, "", err
	})
	return b
}

// Sources is gotermboard.Board's.
func (b *forecastBoard) Sources() []gotermboard.Refresher {
	return []gotermboard.Refresher{b.forecast, b.sparks.source}
}

// Groupings is gotermboard.Board's.
func (b *forecastBoard) Groupings() []string { return nil }

// readOnce reads the forecast and the score history, and exits only on the forecast's failure,
// because a missing spark still leaves every date drawn.
func (b *forecastBoard) readOnce(ctx context.Context) error {
	gotermboard.RefreshAll(ctx, b.forecast, b.sparks.source)
	return b.forecastFailure
}

// Frame is gotermboard.Board's.
func (b *forecastBoard) Frame(now time.Time, _ string) gotermboard.Frame {
	frame := gotermboard.Frame{Columns: forecastColumns}
	status := b.forecast.Status()
	if status.ReadAt.IsZero() {
		frame.Strip = []gotermboard.Line{b.stripLine(now, nil)}
		if status.Fault != "" {
			frame.Strip = append(frame.Strip, gotermboard.Line{})
			frame.Groups = []gotermboard.Group{tabNotice(tabForecast, gotermboard.C("The forecast is unread: "+status.Fault, gotermboard.Red))}
		}
		return frame
	}
	read := b.forecast.Value()
	frame.Strip = []gotermboard.Line{b.stripLine(now, &read), {}}
	parts := make([]gotermboard.Group, 0, len(read.Lanes))
	for _, lane := range read.Lanes {
		parts = append(parts, b.laneGroup(read, lane))
	}
	frame.Groups = underColumnTitles(tabForecast, parts)
	return frame
}

func (b *forecastBoard) stripLine(now time.Time, read *api.Forecast) gotermboard.Line {
	line := gotermboard.Line{
		gotermboard.C("slate · forecast", gotermboard.Bold),
		gotermboard.C("   "+now.Format("15:04:05")+"   ", ""),
	}
	if read != nil {
		line = append(line, gotermboard.C(fmt.Sprintf("costs in %s · up to %d weeks of closes · %d runs · %d-week horizon   ",
			read.Unit, read.WeeksOfHistory, read.Runs, read.HorizonWeeks), ""))
	}
	return append(line, gotermboard.ReadStatus([]gotermboard.Status{b.forecast.Status(), b.sparks.source.Status()}, now)...)
}

// laneGroup is a lane's slots in the order, under its rates, its weeks oldest first and why
// none of its slots has a date, where none has.
func (b *forecastBoard) laneGroup(read api.Forecast, lane api.LaneForecast) gotermboard.Group {
	left := 0.0
	for _, slot := range lane.Slots {
		left += slot.CostLeft
	}
	group := gotermboard.Group{
		Key: "lane:" + lane.Lane, Heading: true, Still: true, Gap: true,
		Title: gotermboard.Line{gotermboard.C(fmt.Sprintf("%s lane · %d %s · %s left", lane.Lane, len(lane.Slots), plural(len(lane.Slots), "slot", "slots"), amount(left)), groupTone)},
	}
	rates := fmt.Sprintf("%d weeks of closes", lane.WeeksOfCloses)
	if lane.ClosedPerWeek != nil && lane.ArrivingPerWeek != nil {
		rates = fmt.Sprintf("closes %s a week · arrivals %s a week · %s", amount(*lane.ClosedPerWeek), amount(*lane.ArrivingPerWeek), rates)
	}
	group.Below = []gotermboard.Line{dimLine(rates)}
	if len(lane.Weeks) > 0 {
		closed, filed := make([]string, len(lane.Weeks)), make([]string, len(lane.Weeks))
		for at, week := range lane.Weeks {
			closed[at], filed[at] = amount(week.Closed), amount(week.Arrived)
		}
		group.Below = append(group.Below, dimLine(fmt.Sprintf("closed %s a week, filed %s a week, oldest first", strings.Join(closed, " "), strings.Join(filed, " "))))
	}
	if lane.Note != nil {
		group.Below = append(group.Below, gotermboard.Line{gotermboard.C(*lane.Note, gotermboard.Yellow)})
	}
	for _, slot := range lane.Slots {
		group.Rows = append(group.Rows, b.slotRow(read, lane, slot))
	}
	if len(lane.Slots) == 0 {
		group.Below = append(group.Below, dimLine("No open slot."))
	}
	return group
}

// finishCell is a slot's day, or why it has none in the reason's short words.
func finishCell(day, undated *string) gotermboard.Cell {
	if day != nil {
		return gotermboard.C(*day, "")
	}
	return gotermboard.C(dayOrWhy(day, undated), gotermboard.Yellow)
}

// slotEntities is what a slot names: its initiative, or its issue and that issue's initiative.
func slotEntities(slot api.SlotForecast) []gotermboard.EntityRef {
	refs := []gotermboard.EntityRef{recordEntity(slot.Kind, slot.Number)}
	if slot.Kind == api.RecordKindIssue && slot.Initiative != nil {
		refs = append(refs, recordEntity(entityKindInitiative, *slot.Initiative))
	}
	return refs
}

func (b *forecastBoard) slotRow(read api.Forecast, lane api.LaneForecast, slot api.SlotForecast) gotermboard.Row {
	return gotermboard.Row{
		Key:      "slot:" + lane.Lane + ":" + strconv.Itoa(slot.Number),
		Entities: slotEntities(slot),
		Cells: []gotermboard.Cell{
			gotermboard.C(strconv.Itoa(slot.Position), dimCode),
			gotermboard.C(strconv.Itoa(slot.Number), gotermboard.Cyan),
			gotermboard.C(slot.Title, ""),
			gotermboard.C(amount(slot.CostLeft), ""),
			gotermboard.C(amount(slot.CostAhead), dimCode),
			finishCell(slot.P50Date, slot.Undated),
			finishCell(slot.P85Date, slot.Undated),
			b.sparks.spark(slot.Number),
		},
		Text:        strings.Join([]string{filterNumber(slot.Number), slot.Title}, " "),
		ReaderTitle: fmt.Sprintf("%s %d", slot.Kind, slot.Number),
		Document:    func(int) []gotermboard.Line { return b.slotRead(read, lane, slot) },
	}
}

// slotRead is why a slot finishes when it does: its cost, what sits ahead of it, and each date
// or the reason it has none.
func (b *forecastBoard) slotRead(read api.Forecast, lane api.LaneForecast, slot api.SlotForecast) []gotermboard.Line {
	weeks := func(count *int) string {
		if count == nil {
			return ""
		}
		return fmt.Sprintf(" · in %d %s", *count, plural(*count, "week", "weeks"))
	}
	lines := []gotermboard.Line{
		heading(fmt.Sprintf("%d %s", slot.Number, slot.Title)),
		{gotermboard.C("lane      ", dimCode), gotermboard.C(fmt.Sprintf("%s · slot %d of %d", lane.Lane, slot.Position, len(lane.Slots)), "")},
		{gotermboard.C("left      ", dimCode), gotermboard.C(fmt.Sprintf("%s %s, priced by %s", amount(slot.CostLeft), read.Unit, strings.ReplaceAll(slot.CostBasis, "_", " ")), "")},
		{gotermboard.C("ahead     ", dimCode), gotermboard.C(fmt.Sprintf("%s %s left in the slots ahead of it", amount(slot.CostAhead), read.Unit), "")},
		{gotermboard.C("p50       ", dimCode), gotermboard.C(dayOrWhy(slot.P50Date, slot.Undated)+weeks(slot.P50Weeks), "")},
		{gotermboard.C("p85       ", dimCode), gotermboard.C(dayOrWhy(slot.P85Date, slot.Undated)+weeks(slot.P85Weeks), "")},
	}
	if slot.Undated != nil {
		why := undatedSentences[*slot.Undated]
		if *slot.Undated == "beyond_horizon" {
			why = fmt.Sprintf("%s of %d weeks", why, read.HorizonWeeks)
		}
		lines = append(lines, gotermboard.Line{gotermboard.C("undated   ", dimCode), gotermboard.C(cmp.Or(why, *slot.Undated), gotermboard.Yellow)})
	}
	if spark := scoreSpark(b.sparks.source.Value().byNumber[slot.Number]); strings.TrimSpace(spark) != "" {
		lines = append(lines, gotermboard.Line{gotermboard.C("score     ", dimCode), gotermboard.C(spark, gotermboard.Cyan), gotermboard.C(fmt.Sprintf("  the last %d days", scoreDaysShown), dimCode)})
	}
	return lines
}

// forecastSnapshot is what --json prints, as tui-forecast.schema.json describes it.
type forecastSnapshot struct {
	SchemaVersion int                  `json:"schema_version"`
	TakenAt       time.Time            `json:"taken_at"`
	Tab           string               `json:"tab"`
	Forecast      api.Forecast         `json:"forecast"`
	PlacedScores  *api.PlacedScoreDays `json:"placed_scores"`
	Reads         []gotermboard.Status `json:"reads"`
}

// Snapshot is what --json prints of the tab.
func (b *forecastBoard) Snapshot(now time.Time) forecastSnapshot {
	read := b.forecast.Value()
	read.Lanes, read.Groups = listed(read.Lanes), listed(read.Groups)
	read.Lanes = slices.Clone(read.Lanes)
	for at := range read.Lanes {
		read.Lanes[at].Weeks, read.Lanes[at].Slots = listed(read.Lanes[at].Weeks), listed(read.Lanes[at].Slots)
	}
	return forecastSnapshot{
		SchemaVersion: forecastSchemaVersion, TakenAt: now, Tab: tabForecast, Forecast: read,
		PlacedScores: b.sparks.printed(),
		Reads:        []gotermboard.Status{b.forecast.Status(), b.sparks.source.Status()},
	}
}
