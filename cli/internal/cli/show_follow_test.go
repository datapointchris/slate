package cli

import (
	"context"
	"errors"
	"io"
	"strings"
	"sync"
	"testing"
	"time"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// feedAnswers serves one record list and a change feed whose pages the test lays out by cursor. A
// cursor with no page answers 500, as an API that stopped answering does.
type feedAnswers struct {
	slateclient.StrictServerInterface
	t        *testing.T
	pages    map[string]feedPage
	listedAt []string
	mu       sync.Mutex
	lists    int
}

type feedPage struct {
	events   []slateclient.ResourceChangedEvent
	next     string
	restored bool
}

func (f *feedAnswers) RecordsReadMany(context.Context, slateclient.RecordsReadManyRequestObject) (slateclient.RecordsReadManyResponseObject, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	cursor := f.listedAt[min(f.lists, len(f.listedAt)-1)]
	f.lists++
	status := "open"
	return slateclient.RecordsReadMany200JSONResponse{
		Body:    []slateclient.RecordListed{{Number: 4048, Kind: "issue", Title: "Follow the feed", Status: &status}},
		Headers: slateclient.RecordsReadMany200ResponseHeaders{SlateFeedCursor: &cursor},
	}, nil
}

func (f *feedAnswers) ChangesRead(ctx context.Context, r slateclient.ChangesReadRequestObject) (slateclient.ChangesReadResponseObject, error) {
	if accept := slatefake.RequestHeader(ctx).Get("Accept"); accept != transport.CloudEventsBatchMediaType {
		f.t.Errorf("the follow asked the feed for %q, want %q", accept, transport.CloudEventsBatchMediaType)
	}
	page, ok := f.pages[*r.Params.After]
	switch {
	case !ok:
		return nil, errors.New("the feed stopped answering")
	case page.restored:
		return slateclient.ChangesRead410JSONResponse{Error: "Gone", Code: "feed_restored", Epoch: 2, Start: "2.0.40", Message: "the trail was restored"}, nil
	}
	return slateclient.ChangesRead200ApplicationCloudeventsBatchPlusJSONResponse{
		Body:    page.events,
		Headers: slateclient.ChangesRead200ResponseHeaders{SlateFeedCursor: &page.next},
	}, nil
}

func statusChanged(subject, from, to, cursor string) slateclient.ResourceChangedEvent {
	actor, flow := "chris", "3f2a9c1e0b7d4e21"
	return slateclient.ResourceChangedEvent{
		ID: "77/" + subject, Source: slateclient.Slate, Specversion: slateclient.N10, Type: slateclient.SlateResourceChanged,
		Datacontenttype: slateclient.ApplicationJSON, Subject: subject, Feedcursor: cursor,
		Time: time.Date(2026, 12, 4, 19, 2, 11, 0, time.UTC),
		Data: slateclient.RecordChange{
			ID: 77, TableName: "issues", RecordID: "4048", IsOwnRow: true, Operation: slateclient.Update,
			Actor: &actor, FlowID: &flow, ChangedTS: time.Date(2026, 12, 4, 19, 2, 11, 0, time.UTC),
			Changes: map[string]any{"status": map[string]any{"old": from, "new": to}, "updated_ts": map[string]any{"old": "a", "new": "b"}},
		},
	}
}

func quickFeed(t *testing.T) {
	t.Helper()
	poll, retry := feedPollInterval, feedRetryUnit
	feedPollInterval, feedRetryUnit = time.Millisecond, time.Millisecond
	t.Cleanup(func() { feedPollInterval, feedRetryUnit = poll, retry })
}

// The follow prints the list, then each change after the cursor that the list answered: the write
// between the list and the first poll included, and nothing on another collection. A restore reads
// the list again and prints one line. A feed that stops answering exits 4.
func TestShowFollowPrintsTheListThenEachWriteAndRelistsOnARestore(t *testing.T) {
	quickFeed(t)
	answers := &feedAnswers{t: t, listedAt: []string{"1.10.5", "2.0.40"}, pages: map[string]feedPage{
		"1.10.5": {next: "1.11.7", events: []slateclient.ResourceChangedEvent{
			statusChanged("slate/records/4048", "open", "in-progress", "1.11.6"),
			statusChanged("slate/worklogs/4048.1", "open", "done", "1.11.7"),
		}},
		"1.11.7": {restored: true},
		"2.0.40": {next: "2.12.41", events: []slateclient.ResourceChangedEvent{statusChanged("slate/records/4048", "in-progress", "done", "2.12.41")}},
	}}
	server := slatefake.Serve(t, answers)
	handToken(t, server.URL, "handed-access-token")

	out, _, err := runCapturing(t, "show", "slate/records", "--follow")
	lines := strings.Split(strings.TrimSpace(out), "\n")
	if exitCodeFor(err) != 4 || len(lines) != 5 {
		t.Fatalf("show slate/records --follow = exit %d (%v), %d lines; want exit 4 and the list's 2, 2 changes and a restore:\n%s", exitCodeFor(err), err, len(lines), out)
	}
	if !strings.Contains(lines[1], "#4048") {
		t.Errorf("line 2 = %q, want the listed #4048", lines[1])
	}
	for i, want := range []string{"slate/records/4048  issues update  status: open → in-progress  chris by hand  flow 3f2a9c1e", "feed restored on slate; read slate/records again (1 rows), following from 2.0.40", "slate/records/4048  issues update  status: in-progress → done"} {
		if !strings.Contains(lines[2+i], want) {
			t.Errorf("line %d = %q, want it to hold %q", 3+i, lines[2+i], want)
		}
	}
}

// --since alone prints the changes after the cursor and exits once the feed has nothing newer, and
// reads no list first.
func TestShowSinceAlonePrintsTheChangesAndExits(t *testing.T) {
	quickFeed(t)
	answers := &feedAnswers{t: t, pages: map[string]feedPage{
		"1.10.5": {next: "1.11.7", events: []slateclient.ResourceChangedEvent{statusChanged("slate/records/4048", "open", "in-progress", "1.11.6")}},
		"1.11.7": {next: "1.11.7"},
	}}
	server := slatefake.Serve(t, answers)
	handToken(t, server.URL, "handed-access-token")

	out, _, err := runCapturing(t, "show", "slate/records", "--since", "1.10.5", "--json")
	if err != nil || answers.lists != 0 || strings.Count(out, "\n") != 1 || !strings.Contains(out, `"feedcursor":"1.11.6"`) {
		t.Errorf("show slate/records --since 1.10.5 --json = %q, %v after %d lists; want the one event as a line, exit 0, no list", out, err, answers.lists)
	}
}

// A record's full name reads what its number reads.
func TestShowTakesARecordsFullNameAsItsNumber(t *testing.T) {
	answers := readRecordedAnswers(t)
	server := slatefake.Serve(t, answers)
	handToken(t, server.URL, "handed-access-token")
	name := recorded[struct{ Name string }](answers, "GET /records/{number} issue").Name

	byNumber, _, err := runCapturing(t, "show", strings.TrimPrefix(name, "slate/records/"), "--json")
	if err != nil {
		t.Fatal(err)
	}
	byName, _, err := runCapturing(t, "show", name, "--json")
	if err != nil || byName != byNumber {
		t.Errorf("show %s --json = %q, %v; want what its number printed:\n%s", name, byName, err, byNumber)
	}
}

// A name outside the grammar is a usage mistake, on show and on a command that takes a number.
func TestAMalformedNameExits2(t *testing.T) {
	for _, args := range [][]string{{"show", "slate/record/4048"}, {"issues", "show", "slate/record/4048"}} {
		if _, _, err := runCapturing(t, args...); exitCodeFor(err) != 2 {
			t.Errorf("slate %s = %v (exit %d); want exit 2", strings.Join(args, " "), err, exitCodeFor(err))
		}
	}
}

// foldedRecord answers a read of a retired number with the record it leads to, as the API does for
// a number that an idea's fold retired.
type foldedRecord struct {
	*feedAnswers
	record slateclient.RecordResource
}

func (f foldedRecord) RecordsReadOne(context.Context, slateclient.RecordsReadOneRequestObject) (slateclient.RecordsReadOneResponseObject, error) {
	cursor := f.listedAt[0]
	return slateclient.RecordsReadOne200ApplicationVndFleetResourcePlusJSONResponse{
		Body: f.record, Headers: slateclient.RecordsReadOne200ResponseHeaders{SlateFeedCursor: &cursor},
	}, nil
}

// `slate show <a folded idea's number> --follow --json` prints the record that the number leads to,
// then each change that the feed names under that record's own name.
func TestShowFollowOfAFoldedNumberFollowsTheRecordItLeadsTo(t *testing.T) {
	quickFeed(t)
	recordedAnswers := readRecordedAnswers(t)
	record := recorded[slateclient.RecordResource](recordedAnswers, "GET /records/{number} issue")
	name := recorded[struct{ Name string }](recordedAnswers, "GET /records/{number} issue").Name
	answers := foldedRecord{record: record, feedAnswers: &feedAnswers{t: t, listedAt: []string{"1.10.5"}, pages: map[string]feedPage{
		"1.10.5": {next: "1.11.7", events: []slateclient.ResourceChangedEvent{statusChanged(name, "open", "done", "1.11.6")}},
	}}}
	server := slatefake.Serve(t, answers)
	handToken(t, server.URL, "handed-access-token")

	out, errs, err := runCapturing(t, "show", "1", "--follow", "--json")
	if exitCodeFor(err) != 4 || strings.Count(out, "\n") != 2 || !strings.Contains(out, `"subject":"`+name+`"`) {
		t.Errorf("show 1 --follow --json, with 1 leading to %s = exit %d (%v):\n%s%s\nwant the read and its event, then exit 4", name, exitCodeFor(err), err, out, errs)
	}
}

// An interrupt stops a follow with the cursor to resume at and exit 130, not the 0 of a finished read.
func TestAnInterruptedFollowExits130NamingItsCursor(t *testing.T) {
	quickFeed(t)
	answers := &feedAnswers{t: t, pages: map[string]feedPage{"1.10.5": {next: "1.10.5"}}}
	server := slatefake.Serve(t, answers)
	handToken(t, server.URL, "handed-access-token")

	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	root := NewRootCommand()
	var errs strings.Builder
	root.SetOut(io.Discard)
	root.SetErr(&errs)
	root.SetArgs([]string{"show", "slate/records", "--since", "1.10.5", "--follow"})
	err := root.ExecuteContext(ctx)
	if exitCodeFor(err) != statusInterrupted || !strings.Contains(errs.String(), "Stopped at cursor 1.10.5") {
		t.Errorf("an interrupted follow = exit %d (%v), stderr %q; want exit 130 naming cursor 1.10.5", exitCodeFor(err), err, errs.String())
	}
}
