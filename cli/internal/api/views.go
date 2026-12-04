package api

import (
	"encoding/json"
	"fmt"
)

// Project copies the fields that a view shares with a generated answer, matched by JSON key.
// The generated types carry flat what the CLI's views gather, such as the counts on every board
// row or the score standing of every kind of record, so one view draws each answer that holds
// those fields.
func Project[View any](answer any) View {
	var view View
	encoded, err := json.Marshal(answer)
	if err == nil {
		err = json.Unmarshal(encoded, &view)
	}
	if err != nil {
		panic(fmt.Sprintf("project %T onto %T: %v", answer, view, err))
	}
	return view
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
