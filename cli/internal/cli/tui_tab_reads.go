package cli

import (
	"cmp"
	"context"
	"fmt"
	"reflect"
	"slices"
	"strings"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

// Each tab's reads name the tab as their caller, and each read of a route that answers no
// resource asks only for the keys that some tab's frame draws. docs/live-board.md says why.

// tabCaller is the caller that slate's spans name for a tab's reads: slate-tui/ and the tab's
// name as --view takes it.
func tabCaller(tab string) string { return "slate-tui/" + tab }

// readsAs is read, sent as tab's caller over any caller slate inherited.
func readsAs[T any](tab string, read func(context.Context) (T, string, error)) func(context.Context) (T, string, error) {
	caller := tabCaller(tab)
	return func(ctx context.Context) (T, string, error) { return read(withCallerName(ctx, caller)) }
}

type wholeReadsKey struct{}

// readingWhole is ctx under which no tab cuts a read. --json reads under it, because each tab's
// snapshot prints its reads whole, as each tab's schema describes them.
func readingWhole(ctx context.Context) context.Context {
	return context.WithValue(ctx, wholeReadsKey{}, true)
}

// cutTo is ctx asking each read sent under it for only the keys fields names, except under
// readingWhole.
func cutTo(ctx context.Context, fields drawnFields) context.Context {
	if whole, _ := ctx.Value(wholeReadsKey{}).(bool); whole {
		return ctx
	}
	return transport.CutAnswer(ctx, string(fields))
}

// drawnFields is a `fields` list naming every key of an answer but those that no tab draws.
type drawnFields string

// The field list of each read that a tab cuts. Each names every key of the answer's type but the
// paths listed, which no tab's frame, panel or key reads. A key the API adds later is read, so
// only a key listed here can draw blank. Drawing one means taking it off its list.
var (
	initiativeBoardFields = fieldsExcept[api.InitiativeBoard](
		"days", "zone",
		"initiatives.closed_ts", "initiatives.stage", "initiatives.tags", "initiatives.touched_ts",
		"initiatives.claim.directory", "initiatives.claim.ended_by", "initiatives.claim.flow_id", "initiatives.claim.host",
		"initiatives.claim.id", "initiatives.claim.record_number", "initiatives.claim.started_ts", "initiatives.claim.worklog",
		"initiatives.claim.waiting.ended_by",
		"initiatives.issues.benefit_per_week", "initiatives.issues.benefit_unit", "initiatives.issues.cost",
		"initiatives.issues.cost_basis", "initiatives.issues.cost_unit", "initiatives.issues.effective_score",
		"initiatives.issues.placed_score", "initiatives.issues.footprint.joined_by", "initiatives.issues.footprint.joined_ts",
	)
	queueBoardFields = fieldsExcept[api.QueueBoard](append(eachQueueBoardList(
		"initiative.autofix", "initiative.id", "initiative.status", "open_count", "ready_overlaps",
		"overlaps.expires_ts", "overlaps.kind", "waiting.ended_by",
	), "read_ts")...)
	repoBoardFields    = fieldsExcept[api.RepoBoard]("days", "zone", "repos.ready.effective_band")
	forecastFields     = fieldsExcept[api.Forecast]("by", "generated_ts", "groups", "zone", "lanes.no_finish", "lanes.too_little_history", "lanes.slots.pursuits", "lanes.weeks.week_start")
	documentListFields = fieldsExcept[api.ListedDocument](
		"created_ts", "record.status",
		"latest.fields", "latest.flow_id", "latest.line_count", "latest.session", "latest.written_by",
	)
	recordTotalsFields = fieldsExcept[api.WorkTotals]("amounts_outside_worklogs", "by_step", "link_counts", "message_count", "scope", "tokens_by_model")
)

// eachQueueBoardList is each path under both the queue's rows and the claimed ones.
func eachQueueBoardList(paths ...string) []string {
	var both []string
	for _, list := range []string{"queue", "claimed"} {
		for _, path := range paths {
			both = append(both, list+"."+path)
		}
	}
	return both
}

// fieldsExcept is every JSON key of T but the paths undrawn names, as few paths as name them: a
// key holding none of undrawn is named whole. It panics where a path names no key of T, so a
// renamed key fails the first test that loads the package.
func fieldsExcept[T any](undrawn ...string) drawnFields {
	unmatched := map[string]bool{}
	for _, path := range undrawn {
		unmatched[path] = true
	}
	var kept []string
	keepKeys(reflect.TypeFor[T](), "", undrawn, unmatched, &kept)
	if len(unmatched) > 0 {
		missing := make([]string, 0, len(unmatched))
		for path := range unmatched {
			missing = append(missing, path)
		}
		slices.Sort(missing)
		panic(fmt.Sprintf("%v has no key at %s", reflect.TypeFor[T](), strings.Join(missing, ", ")))
	}
	return drawnFields(strings.Join(kept, ","))
}

// keepKeys adds to kept each key of the object t at prefix but the undrawn ones, naming a key
// whole where no undrawn path lies under it, and takes each undrawn path it meets off unmatched.
func keepKeys(t reflect.Type, prefix string, undrawn []string, unmatched map[string]bool, kept *[]string) {
	t = heldType(t)
	if t.Kind() != reflect.Struct {
		return
	}
	for field := range t.Fields() {
		name, _, _ := strings.Cut(field.Tag.Get("json"), ",")
		if name == "-" || !field.IsExported() {
			continue
		}
		if field.Anonymous && name == "" {
			keepKeys(field.Type, prefix, undrawn, unmatched, kept)
			continue
		}
		path := prefix + cmp.Or(name, field.Name)
		if slices.Contains(undrawn, path) {
			delete(unmatched, path)
			continue
		}
		if !slices.ContainsFunc(undrawn, func(undrawn string) bool { return strings.HasPrefix(undrawn, path+".") }) {
			*kept = append(*kept, path)
			continue
		}
		keepKeys(field.Type, path+".", undrawn, unmatched, kept)
	}
}

// heldType is the type a JSON value of t holds its keys in, through pointers and lists.
func heldType(t reflect.Type) reflect.Type {
	for t.Kind() == reflect.Pointer || t.Kind() == reflect.Slice || t.Kind() == reflect.Array {
		t = t.Elem()
	}
	return t
}
