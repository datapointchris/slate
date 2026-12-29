package cli

import (
	"cmp"
	"context"
	"fmt"
	"reflect"
	"slices"
	"strings"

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

// drawnFields is a `fields` list naming every key of an answer but those that no tab draws. Each
// tab's board file holds its list beside the read that sends it. A list names keys by leaving the
// undrawn ones out, so a key that the generated type gains is asked for at the next build. Only a
// key left out can draw blank. Each tab's tests serve their answers cut by its list, so a drawn
// key left out fails them.
type drawnFields string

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
