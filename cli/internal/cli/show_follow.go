package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"net/http"
	"os"
	"os/signal"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

// A follow prints what is shown, then each change to it as the change feed serves it: one line per
// event, or with --json the event itself. The read answers a cursor, and the follow reads the feed
// from it. So a write between the read and the first poll is printed, and none is missed.

var (
	// feedPollInterval is how long a caught-up follow waits before it reads the feed again.
	feedPollInterval = 2 * time.Second
	// feedRetryUnit scales the wait between attempts at a feed read that got no answer.
	feedRetryUnit = time.Second
)

// feedReadAttempts bounds the attempts at one feed read, under cli-design.md's retry rule. The
// waits between attempts grow by powers of two of feedRetryUnit, jittered, up to feedRetryCap.
const feedReadAttempts = 3

const feedRetryCap = 20 * time.Second

// statusInterrupted is the status of a follow stopped by SIGINT or SIGTERM, wherever it landed.
const statusInterrupted = 130

var cursorShape = regexp.MustCompile(`^\d+\.\d+\.\d+$`)

// errNoFeedCursor is an API that answered a read without Slate-Feed-Cursor, so it predates the
// change feed's CloudEvents.
var errNoFeedCursor = errors.New("the API answered no Slate-Feed-Cursor, so it predates following a read; --follow needs a newer API")

// feedWatch is one `slate show` that follows what it shows. Each read sets the target's name to
// the name that the API answered. A retired number or a renumbered worklog reads the record it
// leads to, and the feed names that record, not the name typed.
type feedWatch struct {
	cmd    *cobra.Command
	client *api.Client
	target shown
	asJSON bool
}

// checkFollowFlags refuses a --since that is no cursor and a --limit on one record.
func checkFollowFlags(cmd *cobra.Command, target shown, since string) error {
	if since != "" && !cursorShape.MatchString(since) {
		return goclikit.UsageError(fmt.Errorf("--since %q is no feed cursor: pass the <epoch>.<xact>.<row> a read or an event answered, such as 3.81234.5501", since))
	}
	if cmd.Flags().Changed("limit") && !target.isCollection() {
		return goclikit.UsageError(errors.New("--limit caps a collection's read, such as slate/records; one record has no rows to cap"))
	}
	return nil
}

// startCursor runs show, the read a follow prints first, and answers where the feed stood before it.
// show answers the name of what it printed.
func (w *feedWatch) startCursor(show func() (string, error)) (string, error) {
	before := w.cmd.Context()
	ctx, kept := transport.KeepAnsweredHeader(before)
	w.cmd.SetContext(ctx)
	defer w.cmd.SetContext(before)
	name, err := show()
	if err != nil {
		return "", err
	}
	w.answeredName(name)
	cursor := kept.Get(api.FeedCursorHeader)
	if cursor == "" {
		return "", errNoFeedCursor
	}
	return cursor, nil
}

func (w *feedWatch) answeredName(name string) {
	if name != "" && !w.target.isCollection() {
		w.target.name = name
	}
}

// readShown reads what is shown once and prints nothing. It answers the feed's cursor, how many
// rows the read held, and under --json the resource body. It keeps the name that the read answered.
func (w *feedWatch) readShown(ctx context.Context, limit *int) (string, int, json.RawMessage, error) {
	ctx, kept := transport.KeepAnsweredHeader(ctx)
	var answer *transport.ResourceAnswer
	if w.asJSON {
		ctx, answer = transport.AskForResource(ctx)
	}
	count, name := 1, ""
	var err error
	switch {
	case w.target.isCollection() && w.target.isWorklog():
		var worklogs []api.Worklog
		worklogs, err = w.client.ListWorklogs(ctx, api.WorklogFilter{}, limit)
		count = len(worklogs)
	case w.target.isCollection():
		var records []api.RecordListed
		records, err = w.client.ListRecords(ctx, api.RecordFilter{}, limit)
		count = len(records)
	case w.target.isWorklog():
		var worklog api.Worklog
		worklog, err = w.client.GetWorklog(ctx, w.target.ref)
		name = worklogResourceName(worklog.Name)
	default:
		var record api.Record
		record, err = w.client.GetRecord(ctx, w.target.ref, issueZone(), nil)
		name = recordResourceName(record.Number)
	}
	if err != nil {
		return "", 0, nil, err
	}
	cursor := kept.Get(api.FeedCursorHeader)
	if cursor == "" {
		return "", 0, nil, errNoFeedCursor
	}
	if answer == nil {
		w.answeredName(name)
		return cursor, count, nil, nil
	}
	var named struct {
		Name string `json:"name"`
	}
	if json.Unmarshal(answer.Body, &named) == nil {
		w.answeredName(named.Name)
	}
	return cursor, count, answer.Body, nil
}

// readAgain reads what is shown once more after a restore, and answers the feed's new cursor and
// how many rows the read held. With --json it prints the read as one line, so a reader replaces
// what it held with it.
func (w *feedWatch) readAgain(ctx context.Context, limit *int) (string, int, error) {
	cursor, count, body, err := w.readShown(ctx, limit)
	if err != nil || body == nil {
		return cursor, count, err
	}
	return cursor, count, printLine(w.cmd.OutOrStdout(), body)
}

// printRead prints a --json follow's first read as one line, and answers the feed's cursor.
func (w *feedWatch) printRead(limit *int) (string, error) {
	cursor, _, err := w.readAgain(w.cmd.Context(), limit)
	return cursor, err
}

// follow prints each event on what is shown after cursor. Without keepGoing it stops once the feed
// has nothing newer, as journalctl --since does. A 410 feed_restored reads what is shown again,
// prints one line, and goes on from the cursor that read answered.
func (w *feedWatch) follow(cursor string, keepGoing bool, limit *int) error {
	ctx, stop := signal.NotifyContext(w.cmd.Context(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	out, errs := w.cmd.OutOrStdout(), w.cmd.ErrOrStderr()
	if keepGoing {
		_, _ = fmt.Fprintf(errs, "Following %s from cursor %s.\n", w.target.name, cursor)
	}
	for {
		page, err := readFeedAnswered(ctx, w.client, cursor)
		switch {
		case ctx.Err() != nil:
			return w.stopped(cursor)
		case isFeedRestored(err):
			restored, count, err := w.readAgain(ctx, limit)
			if ctx.Err() != nil {
				return w.stopped(cursor)
			} else if err != nil {
				return handleAPIError(err)
			}
			if !w.asJSON {
				_, _ = fmt.Fprintln(out, restoredLine(w.target, count, restored, time.Now()))
			}
			cursor = restored
			continue
		case noAnswer(err):
			return fmt.Errorf("the change feed gave no answer in %d attempts at cursor %s; slate show %s --since %s --follow resumes there: %w",
				feedReadAttempts, cursor, w.target.name, cursor, err)
		case err != nil:
			return handleAPIError(err)
		}
		for _, event := range page.Events {
			if !w.target.holds(event.Subject) {
				continue
			}
			if err := w.printEvent(out, event); err != nil {
				return err
			}
		}
		if page.Next != cursor {
			cursor = page.Next
			continue
		}
		if !keepGoing {
			return nil
		}
		select {
		case <-ctx.Done():
			return w.stopped(cursor)
		case <-time.After(feedPollInterval):
		}
	}
}

// stopped says where an interrupted follow stood, so the next one resumes there, and exits 130.
func (w *feedWatch) stopped(cursor string) error {
	_, _ = fmt.Fprintf(w.cmd.ErrOrStderr(), "Stopped at cursor %s; slate show %s --since %s --follow resumes here.\n", cursor, w.target.name, cursor)
	return exitCode(statusInterrupted)
}

func (w *feedWatch) printEvent(out io.Writer, event api.FeedEvent) error {
	if w.asJSON {
		return printLine(out, event.Raw)
	}
	_, err := fmt.Fprintln(out, eventLine(event.ResourceChangedEvent))
	return err
}

// readFeedAnswered reads the feed after cursor, again where the API gave no answer, up to
// feedReadAttempts in all.
func readFeedAnswered(ctx context.Context, client *api.Client, cursor string) (api.FeedPage, error) {
	for attempt := 1; ; attempt++ {
		page, err := client.ReadFeedEvents(ctx, cursor, nil)
		if err == nil || !noAnswer(err) || attempt == feedReadAttempts || ctx.Err() != nil {
			return page, err
		}
		wait := min(feedRetryUnit<<(attempt-1), feedRetryCap)
		select {
		case <-ctx.Done():
			return page, err
		case <-time.After(time.Duration(rand.Int64N(int64(wait) + 1))):
		}
	}
}

func isFeedRestored(err error) bool {
	var apiErr *transport.APIError
	return errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusGone && apiErr.Code == "feed_restored"
}

// eventLine is one change as a follow prints it: when, what, the row and how it changed, who
// wrote it, and its flow.
//
//	14:02:11 EST  slate/records/4048  issues update  status: open → in-progress  chris by hand  flow 3f2a9c1e
func eventLine(event api.ResourceChangedEvent) string {
	change := event.Data
	row := change.TableName
	if !change.IsOwnRow {
		row += " " + change.RecordID
	}
	parts := []string{event.Time.Local().Format("15:04:05 MST"), event.Subject, row + " " + string(change.Operation)}
	if columns := columnChanges(change); columns != "" {
		parts = append(parts, columns)
	}
	parts = append(parts, changeWriter(change))
	if flow := strValue(change.FlowID); flow != "" {
		parts = append(parts, "flow "+flow[:min(len(flow), 8)])
	}
	return strings.Join(parts, "  ")
}

// columnChanges names each written column as `column: old → new`, in column order. It leaves out
// updated_ts, because every update stamps it and the line already carries its time.
func columnChanges(change api.RecordChange) string {
	columns := make([]string, 0, len(change.Changes))
	for column := range change.Changes {
		if column != "updated_ts" {
			columns = append(columns, column)
		}
	}
	slices.Sort(columns)
	texts := make([]string, 0, len(columns))
	for _, column := range columns {
		if text, ok := columnChangeText(api.Project[api.ColumnChange](change.Changes[column]), api.Project[api.ReferencedName](change.ReferencedNames[column])); ok {
			texts = append(texts, column+": "+text)
		}
	}
	return strings.Join(texts, "; ")
}

// restoredLine is the one line a follow prints where the trail was restored from a dump.
//
//	14:05:40 EST  feed restored on slate; read slate/records again (212 rows), following from 4.0.98812
func restoredLine(target shown, count int, cursor string, now time.Time) string {
	read := "read " + target.name + " again"
	if target.isCollection() {
		read += fmt.Sprintf(" (%d rows)", count)
	}
	return fmt.Sprintf("%s  feed restored on slate; %s, following from %s", now.Local().Format("15:04:05 MST"), read, cursor)
}

// printLine writes JSON compacted onto one line, as a --json follow prints each read and event.
func printLine(out io.Writer, body json.RawMessage) error {
	var line bytes.Buffer
	if err := json.Compact(&line, body); err != nil {
		return fmt.Errorf("the API's answer is not JSON: %w", err)
	}
	line.WriteByte('\n')
	_, err := line.WriteTo(out)
	return err
}
