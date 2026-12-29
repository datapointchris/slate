package slateclient_test

import (
	"bytes"
	"encoding/json"
	"os"
	"reflect"
	"testing"

	slateclient "github.com/datapointchris/slate/client"
)

// answerRow is one answer the API's suite wrote to resource-answers.json: the route, the schema
// that slate's OpenAPI document names for its answer, the media type it answered, and its body.
type answerRow struct {
	Row         string          `json:"row"`
	Request     string          `json:"request"`
	Schema      string          `json:"schema"`
	ContentType string          `json:"content_type"`
	Body        json.RawMessage `json:"body"`
}

// strictly decodes into the generated type named for the schema, refusing a key the type lacks.
func strictly[T any](raw []byte) (any, error) {
	var value T
	if err := strictDecode(raw, &value); err != nil {
		return nil, err
	}
	return value, nil
}

func strictDecode(raw []byte, target any) error {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	return decoder.Decode(target)
}

var decoders = map[string]func([]byte) (any, error){
	"RecordResource":                 strictly[slateclient.RecordResource],
	"IssueResource":                  strictly[slateclient.IssueResource],
	"WorklogResource":                strictly[*slateclient.WorklogResource],
	"IssueResourceList":              strictly[slateclient.IssueResourceList],
	"InitiativeResourceList":         strictly[slateclient.InitiativeResourceList],
	"IdeaResourceList":               strictly[slateclient.IdeaResourceList],
	"PursuitResourceList":            strictly[slateclient.PursuitResourceList],
	"WorklogResourceList":            strictly[slateclient.WorklogResourceList],
	"RecordResourceList":             strictly[slateclient.RecordResourceList],
	"RecordResourceBatch":            strictly[slateclient.RecordResourceBatch],
	"InitiativeProgressResourceList": strictly[slateclient.InitiativeProgressResourceList],
	"QueueOfResources":               strictly[slateclient.QueueOfResources],
	"IssueResourceWritten":           strictly[slateclient.IssueResourceWritten],
	"InitiativeResourceWritten":      strictly[slateclient.InitiativeResourceWritten],
	"IdeaResourceWritten":            strictly[slateclient.IdeaResourceWritten],
	"PursuitResourceWritten":         strictly[slateclient.PursuitResourceWritten],
	"RecordResourceWritten":          strictly[slateclient.RecordResourceWritten],
	"WorklogResourceWritten":         strictly[slateclient.WorklogResourceWritten],
	"ClaimWritten":                   strictly[slateclient.ClaimWritten],
}

// discriminated is a generated union, which holds its JSON until it is read by its discriminator.
type discriminated interface {
	ValueByDiscriminator() (any, error)
	MarshalJSON() ([]byte, error)
}

// decodeUnions decodes each union inside the value strictly, as the type its discriminator names.
func decodeUnions(value reflect.Value) error {
	if !value.IsValid() {
		return nil
	}
	if value.Kind() == reflect.Struct && value.CanInterface() {
		if union, ok := value.Interface().(discriminated); ok {
			chosen, err := union.ValueByDiscriminator()
			if err != nil {
				return err
			}
			raw, err := union.MarshalJSON()
			if err != nil {
				return err
			}
			target := reflect.New(reflect.TypeOf(chosen))
			if err := strictDecode(raw, target.Interface()); err != nil {
				return err
			}
			return decodeUnions(target.Elem())
		}
	}
	switch value.Kind() {
	case reflect.Pointer, reflect.Interface:
		if !value.IsNil() {
			return decodeUnions(value.Elem())
		}
	case reflect.Struct:
		for i := range value.NumField() {
			if value.Type().Field(i).IsExported() {
				if err := decodeUnions(value.Field(i)); err != nil {
					return err
				}
			}
		}
	case reflect.Slice, reflect.Array:
		for i := range value.Len() {
			if err := decodeUnions(value.Index(i)); err != nil {
				return err
			}
		}
	case reflect.Map:
		for iter := value.MapRange(); iter.Next(); {
			if err := decodeUnions(iter.Value()); err != nil {
				return err
			}
		}
	}
	return nil
}

func TestEachResourceAnswerDecodesIntoTheTypeItsRouteNames(t *testing.T) {
	raw, err := os.ReadFile("../tests/api/testdata/resource-answers.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []answerRow
	if err := json.Unmarshal(raw, &rows); err != nil {
		t.Fatal(err)
	}
	if len(rows) == 0 {
		t.Fatal("resource-answers.json holds no answers")
	}
	for _, row := range rows {
		decode, ok := decoders[row.Schema]
		if !ok {
			t.Errorf("%s answers %s, which this test has no decoder for", row.Request, row.Schema)
			continue
		}
		decoded, err := decode(row.Body)
		if err != nil {
			t.Errorf("%s (%s) as %s: %v", row.Request, row.Row, row.Schema, err)
			continue
		}
		if err := decodeUnions(reflect.ValueOf(decoded)); err != nil {
			t.Errorf("%s (%s) as %s, inside a union: %v", row.Request, row.Row, row.Schema, err)
		}
	}
}
