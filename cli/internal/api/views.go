package api

import (
	"encoding/json"
	"fmt"
	"reflect"
	"slices"
	"strings"
	"sync"
)

// Project copies the fields that a view shares with a generated answer, matched by JSON key. The
// view is either a field group that the API publishes as a schema of its own, such as
// ScoreStanding, or a smaller answer. A larger answer carries the view's fields flat. Project
// panics where the view names a key that the answer's type lacks, so a renamed field fails the
// first test that reaches the call rather than decoding as zero.
func Project[View any](answer any) View {
	var view View
	if missing := keysMissing(reflect.TypeOf(answer), reflect.TypeOf(view)); len(missing) > 0 {
		panic(fmt.Sprintf("project %T onto %T: the answer has no %s", answer, view, strings.Join(missing, ", ")))
	}
	encoded, err := json.Marshal(answer)
	if err == nil {
		err = json.Unmarshal(encoded, &view)
	}
	if err != nil {
		panic(fmt.Sprintf("project %T onto %T: %v", answer, view, err))
	}
	return view
}

var missingKeys sync.Map

// keysMissing is each JSON key of a struct view that the struct answer's type does not carry. It
// compares only two structs. Project reads a slice, a map, or a view with its own decoder whole.
func keysMissing(answer, view reflect.Type) []string {
	for answer != nil && answer.Kind() == reflect.Pointer {
		answer = answer.Elem()
	}
	if answer == nil || answer.Kind() != reflect.Struct || view.Kind() != reflect.Struct ||
		reflect.PointerTo(view).Implements(reflect.TypeFor[json.Unmarshaler]()) {
		return nil
	}
	pair := [2]reflect.Type{answer, view}
	if known, ok := missingKeys.Load(pair); ok {
		return known.([]string)
	}
	carried := jsonKeysOf(answer)
	var missing []string
	for _, key := range jsonKeysOf(view) {
		if !slices.Contains(carried, key) {
			missing = append(missing, key)
		}
	}
	missingKeys.Store(pair, missing)
	return missing
}

// jsonKeysOf is each key that encoding/json writes for a struct type, an embedded struct's
// included.
func jsonKeysOf(t reflect.Type) []string {
	var keys []string
	for field := range t.Fields() {
		name, _, _ := strings.Cut(field.Tag.Get("json"), ",")
		switch {
		case name == "-":
		case field.Anonymous && name == "" && field.Type.Kind() == reflect.Struct:
			keys = append(keys, jsonKeysOf(field.Type)...)
		case !field.IsExported():
		case name == "":
			keys = append(keys, field.Name)
		default:
			keys = append(keys, name)
		}
	}
	return keys
}

// Strings is each value of a generated enum as the string the API sends.
func Strings[Value ~string](values []Value) []string {
	strings := make([]string, len(values))
	for i, value := range values {
		strings[i] = string(value)
	}
	return strings
}

// AmountsOf is what an answer spent by kind, empty where it answers none.
func AmountsOf(amounts *Amounts) Amounts {
	if amounts == nil {
		return nil
	}
	return *amounts
}
