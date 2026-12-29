package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"slices"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gofleetresources"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

// A read's --fields asks the API for only the parts it names, and the API composes only those.
// docs/records.md gives the grammar: paths such as spec.title, field groups such as
// ScoreStanding, and the sets header and header-and-description.
const fieldsHelp = "Answer only these fields, comma-separated: paths such as spec.title, field groups such as " +
	"ScoreStanding, or the sets header and header-and-description. Text prints each selected part, " +
	"or one path's bare value, headed #<n> where several records answer. " +
	"`slate vocabulary --json --fields fields` lists what each read takes"

// none is what a selected field with no value prints.
const none = "(none)"

// fieldsValue refuses an empty --fields, which would name nothing.
type fieldsValue struct{ target *string }

func (v fieldsValue) String() string { return *v.target }

func (v fieldsValue) Type() string { return "fields" }

func (v fieldsValue) Set(raw string) error {
	if strings.Trim(raw, ", ") == "" {
		return errors.New("--fields names nothing: give paths such as spec.title, or a set such as header")
	}
	*v.target = raw
	return nil
}

func addFieldsFlag(cmd *cobra.Command) {
	var fields string
	cmd.Flags().Var(fieldsValue{target: &fields}, "fields", fieldsHelp)
}

// selectedFields is the --fields the command was given, or "" where it was not.
func selectedFields(cmd *cobra.Command) string {
	flag := cmd.Flags().Lookup("fields")
	if flag == nil || !flag.Changed || flag.Value.Type() != "fields" {
		return ""
	}
	return flag.Value.String()
}

func selectsFields(cmd *cobra.Command) bool { return selectedFields(cmd) != "" }

// fieldsRefusal names --changes where the API refuses status.changes without its count, since the
// API's reason names the query parameter that the CLI sends for that flag.
func fieldsRefusal(err error) error {
	var apiErr *transport.APIError
	if errors.As(err, &apiErr) && apiErr.Code == "changes_count_required" {
		return goclikit.UsageError(errors.New("--fields status.changes takes its count from --changes <n>, such as --changes 5"))
	}
	return err
}

func asksForJSON(cmd *cobra.Command) bool {
	asJSON, _ := cmd.Flags().GetBool("json")
	return asJSON
}

// sendingFields is send under a context that asks each of its reads for the fields selected.
func sendingFields(fields string, send func(context.Context) error) func(context.Context) error {
	if fields == "" {
		return send
	}
	return func(ctx context.Context) error { return send(transport.SelectFields(ctx, fields)) }
}

// printSelectedAnswer prints the answer of a read that serves no resource, cut to --fields: one
// path as its bare value in text, and otherwise the cut answer as JSON. A set or a group names no
// key of the answer, so only a path finds a value.
func printSelectedAnswer(cmd *cobra.Command, send func(context.Context) error) error {
	fields := selectedFields(cmd)
	ctx, answer := transport.AskForMediaType(transport.SelectFields(cmd.Context(), fields), transport.SelectedFieldsMediaType)
	if err := send(ctx); err != nil {
		return handleArgumentAPIError(err)
	}
	if items := fieldItems(fields); len(items) == 1 && !asksForJSON(cmd) {
		value, err := decodeOrdered(answer.Body)
		if err != nil {
			return err
		}
		segments := strings.Split(items[0], ".")
		if values := valuesAt(value, segments); len(values) > 0 {
			return printBare(cmd.OutOrStdout(), segments[len(segments)-1], values, time.Now())
		}
	}
	return printBody(cmd.OutOrStdout(), answer.Body)
}

// onePath is the one path inside a resource's section that fields names, where it names one path
// and no set or group. A set or a group names no dot, and neither does a section path such as
// `status`, which prints each key it holds.
func onePath(fields string) (string, bool) {
	items := fieldItems(fields)
	if len(items) != 1 || !strings.Contains(items[0], ".") {
		return "", false
	}
	return items[0], true
}

func fieldItems(fields string) []string {
	var items []string
	for item := range strings.SplitSeq(fields, ",") {
		if item = strings.TrimSpace(item); item != "" {
			items = append(items, item)
		}
	}
	return items
}

// printSelectedResources prints each resource in a cut answer as text. One path prints its bare
// value. That value is headed by the resource that holds it wherever the answer holds several, or
// where among says that the answer prints beside other records' answers. Otherwise each resource
// prints its `#<n> <title>` line, then a line for each selected field, then a section for each
// long one.
func printSelectedResources(out io.Writer, body json.RawMessage, fields string, changes, among bool, now time.Time) error {
	answer, err := decodeOrdered(body)
	if err != nil {
		return err
	}
	resources := resourcesIn(answer)
	if len(resources) == 0 {
		_, err := fmt.Fprintln(out, none)
		return err
	}
	path, one := onePath(fields)
	if one && !changes {
		segments := strings.Split(path, ".")
		var found []headedValue
		for _, resource := range resources {
			at := headedValuesAt(resource, segments, "")
			if len(at) == 0 {
				at = []headedValue{{heading: resourceHeading(resource)}}
			}
			found = append(found, at...)
		}
		if len(found) == 1 && !among {
			return printBare(out, segments[len(segments)-1], []any{found[0].value}, now)
		}
		return printHeadedValues(out, segments[len(segments)-1], found, now)
	}
	items := fieldItems(fields)
	for i, resource := range resources {
		if i > 0 {
			_, _ = fmt.Fprintln(out)
		}
		printSelectedResource(out, resource, items, now)
	}
	return nil
}

// selectedEntry is one key that a cut resource holds in one of its sections.
type selectedEntry struct {
	section, key string
	value        any
}

func printSelectedResource(out io.Writer, resource *jsonObject, items []string, now time.Time) {
	var (
		entries []selectedEntry
		asked   any
	)
	for _, section := range []string{"spec", "status", "metadata"} {
		object, _ := resource.values[section].(*jsonObject)
		if object == nil {
			continue
		}
		for _, key := range object.keys {
			switch {
			case section == "metadata" && key == "identifiers" && !namesIdentifiers(items):
				continue
			case section == "status" && key == "asked_as":
				asked = object.values[key]
				continue
			}
			entries = append(entries, selectedEntry{section, key, object.values[key]})
		}
	}
	heading := resourceHeading(resource)
	if asked, ok := asked.(json.Number); ok {
		_, _ = fmt.Fprintf(out, "#%s leads to %s.\n", asked, heading)
	}
	var lines, sections []selectedEntry
	for _, entry := range entries {
		switch {
		case entry.section == "spec" && entry.key == "title":
			heading += " " + orNone(textOf(entry.value))
		case isSection(entry):
			sections = append(sections, entry)
		default:
			lines = append(lines, entry)
		}
	}
	_, _ = fmt.Fprintln(out, heading)
	p := gotermstyle.PaletteFor(out)
	for _, entry := range lines {
		label := entry.key
		if entry.key == "state" {
			label = "status"
		}
		_, _ = fmt.Fprintf(out, "  %-12s %s\n", label+":", fieldLine(p, entry.key, entry.value, now))
	}
	for _, entry := range sections {
		printFieldSection(out, entry.key, entry.value, now)
	}
}

func namesIdentifiers(items []string) bool {
	return slices.ContainsFunc(items, func(item string) bool {
		return item == "metadata" || item == "metadata.identifiers" || strings.HasPrefix(item, "metadata.identifiers.")
	})
}

// resourceHeading is `#<n>` for a record, or the worklog's name.
func resourceHeading(resource *jsonObject) string {
	metadata, _ := resource.values["metadata"].(*jsonObject)
	if metadata != nil {
		if identifiers, _ := metadata.values["identifiers"].(*jsonObject); identifiers != nil {
			if worklog, ok := identifiers.values[string(gofleetresources.IdentifierSlateWorklog)].(string); ok {
				return worklog
			}
			if number, ok := identifiers.values[string(gofleetresources.IdentifierSlateRecord)].(json.Number); ok {
				return "#" + number.String()
			}
		}
	}
	return textOf(resource.values["name"])
}

// lineKeys are the fields that print on one header line whatever their value holds.
var lineKeys = map[string]bool{"conditions": true, "claim": true}

// sectionKeys are the fields that print as a section of their own after the header lines.
var sectionKeys = map[string]bool{
	"description": true, "acceptance": true, "comments": true, "documents": true, "claims": true,
	"changes": true, "issues": true,
}

func isSection(entry selectedEntry) bool {
	return !lineKeys[entry.key] && (sectionKeys[entry.key] || !isFlat(entry.value))
}

// isFlat is a value that prints on one line: a scalar, a record's summary, or a list of scalars.
func isFlat(value any) bool {
	switch v := value.(type) {
	case *jsonObject:
		return isSummary(v)
	case []any:
		return !slices.ContainsFunc(v, func(item any) bool { return !isScalar(item) })
	default:
		return true
	}
}

func isScalar(value any) bool {
	switch value.(type) {
	case *jsonObject, []any:
		return false
	}
	return true
}

// isSummary is a record's summary, such as an issue's initiative or a worklog's record, which
// names its number beside its title or name.
func isSummary(value any) bool {
	object, ok := value.(*jsonObject)
	if !ok {
		return false
	}
	_, numbered := object.values["number"].(json.Number)
	return numbered && (object.values["title"] != nil || object.values["name"] != nil)
}

// summaryText is a summary as `#<n> <title>`.
func summaryText(object *jsonObject) string {
	title := object.values["title"]
	if title == nil {
		title = object.values["name"]
	}
	return "#" + textOf(object.values["number"]) + " " + textOf(title)
}

// fieldLine is one header field's value: conditions and a claim as every show prints them, and
// any other value as its text.
func fieldLine(p gotermstyle.Palette, key string, value any, now time.Time) string {
	if isEmpty(value) {
		return none
	}
	switch key {
	case "conditions":
		var conditions []api.Condition
		if decodeInto(value, &conditions) == nil {
			return orNone(conditionsLine(p, conditions))
		}
	case "claim":
		var claim api.Claim
		if decodeInto(value, &claim) == nil {
			return claimNote(claim, now)
		}
	}
	return textOf(value)
}

// printFieldSection prints one long field under its own heading, as each kind's show prints it.
func printFieldSection(out io.Writer, key string, value any, now time.Time) {
	switch key {
	case "description", "acceptance":
		_, _ = fmt.Fprintf(out, "\n%s:\n%s\n", titleCase(key), indent(orNone(textOf(value)), "  "))
		return
	}
	body := renderSection(key, value, now)
	count := ""
	if list, ok := value.([]any); ok {
		count = fmt.Sprintf(" (%d)", len(list))
	}
	title := titleCase(key)
	if key == "issues" && holdsResources(value) {
		title = "Unclosed issues"
	}
	if key == "changes" {
		title = "Changes, latest first"
		if changes, ok := value.(*jsonObject); ok {
			rows, _ := changes.values["rows"].([]any)
			count = fmt.Sprintf(" (%d)", len(rows))
		}
	}
	if strings.TrimSpace(body) == "" {
		body = "  " + none + "\n"
	}
	_, _ = fmt.Fprintf(out, "\n%s%s:\n%s", title, count, body)
}

// renderSection is a long field's lines: comments, documents, claims, changes and an initiative's
// issues as each kind's show prints them, and any other value as indented JSON.
func renderSection(key string, value any, now time.Time) string {
	var out bytes.Buffer
	if isEmpty(value) {
		return ""
	}
	switch key {
	case "comments":
		var comments []api.Comment
		if decodeInto(value, &comments) == nil {
			printComments(&out, comments, now)
			return out.String()
		}
	case "documents":
		var documents []api.DocumentSummary
		if decodeInto(value, &documents) == nil {
			printDocumentsTable(&out, documents, now, "  ")
			return out.String()
		}
	case "claims":
		var claims []api.Claim
		if decodeInto(value, &claims) == nil {
			printClaimHistory(&out, claims, now)
			return out.String()
		}
	case "changes":
		var changes struct {
			Rows  []api.RecordChange `json:"rows"`
			Older bool               `json:"older"`
		}
		if decodeInto(value, &changes) == nil {
			var printed bytes.Buffer
			printChanges(&printed, &recordChanges{Rows: changes.Rows, Older: changes.Older}, now)
			// printChanges opens on its own heading, which the section already printed.
			_, rows, _ := strings.Cut(printed.String(), ":\n")
			out.WriteString(rows)
			if changes.Older {
				out.WriteString("  older changes not shown: --changes takes a larger count\n")
			}
			return out.String()
		}
	}
	if holdsResources(value) {
		printResourceRows(&out, value.([]any))
		return out.String()
	}
	if list, ok := value.([]any); ok && !slices.ContainsFunc(list, func(item any) bool { return !isSummary(item) }) {
		for _, item := range list {
			out.WriteString("  " + summaryText(item.(*jsonObject)) + "\n")
		}
		return out.String()
	}
	encoded, _ := json.MarshalIndent(value, "  ", "  ")
	return "  " + string(encoded) + "\n"
}

// holdsResources is a list of whole resources, such as an initiative's unclosed issues.
func holdsResources(value any) bool {
	list, ok := value.([]any)
	return ok && len(list) > 0 && !slices.ContainsFunc(list, func(item any) bool {
		object, ok := item.(*jsonObject)
		return !ok || !isResourceObject(object)
	})
}

// printResourceRows prints one row per resource: its number, state and title.
func printResourceRows(out io.Writer, list []any) {
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	for _, item := range list {
		resource, ok := item.(*jsonObject)
		if !ok || !isResourceObject(resource) {
			continue
		}
		spec, _ := resource.values["spec"].(*jsonObject)
		status, _ := resource.values["status"].(*jsonObject)
		title, state := "", ""
		if spec != nil {
			title = textOf(spec.values["title"])
		}
		if status != nil {
			state = textOf(status.values["state"])
		}
		_, _ = fmt.Fprintf(tw, "  %s\t%s\t%s\n", resourceHeading(resource), orDash(state), title)
	}
	_ = tw.Flush()
}

// printBare prints each value of the field named key as itself: conditions, a claim and each long
// field as a show prints them, a scalar as its text, a list of scalars one to a line, and `(none)`
// for a field with no value. Values that take several lines each are set apart by a blank line.
func printBare(out io.Writer, key string, values []any, now time.Time) error {
	p := gotermstyle.PaletteFor(out)
	rendered := make([]string, 0, len(values))
	several := false
	for _, value := range values {
		text := bareText(p, key, value, now)
		several = several || strings.Contains(text, "\n")
		rendered = append(rendered, text)
	}
	separator := "\n"
	if several {
		separator = "\n\n"
	}
	_, err := fmt.Fprintln(out, strings.Join(rendered, separator))
	return err
}

// headedValue is one value a path finds, under the heading of the resource that holds it.
type headedValue struct {
	heading string
	value   any
}

// headedValuesAt is valuesAt, with each value headed by the innermost resource on its way, such
// as each issue of an initiative's status.issues.
func headedValuesAt(value any, segments []string, heading string) []headedValue {
	if object, ok := value.(*jsonObject); ok && isResourceObject(object) {
		heading = resourceHeading(object)
	}
	if len(segments) == 0 {
		return []headedValue{{heading, value}}
	}
	switch v := value.(type) {
	case []any:
		var found []headedValue
		for _, item := range v {
			found = append(found, headedValuesAt(item, segments, heading)...)
		}
		return found
	case *jsonObject:
		inner, ok := v.values[segments[0]]
		if !ok {
			return nil
		}
		return headedValuesAt(inner, segments[1:], heading)
	}
	return nil
}

// printHeadedValues prints each value beside its resource's heading, or under it where the value
// takes several lines.
func printHeadedValues(out io.Writer, key string, values []headedValue, now time.Time) error {
	p := gotermstyle.PaletteFor(out)
	for i, headed := range values {
		text := bareText(p, key, headed.value, now)
		if !strings.Contains(text, "\n") {
			_, _ = fmt.Fprintf(out, "%s  %s\n", headed.heading, text)
			continue
		}
		if i > 0 {
			_, _ = fmt.Fprintln(out)
		}
		_, _ = fmt.Fprintf(out, "%s\n  %s\n", headed.heading, strings.ReplaceAll(text, "\n", "\n  "))
	}
	return nil
}

func bareText(p gotermstyle.Palette, key string, value any, now time.Time) string {
	switch {
	case isEmpty(value):
		return none
	case key == "conditions" || key == "claim":
		return fieldLine(p, key, value, now)
	case key == "description" || key == "acceptance":
		return textOf(value)
	case sectionKeys[key]:
		return dedent(strings.TrimRight(renderSection(key, value, now), "\n"))
	}
	if list, ok := value.([]any); ok && isFlat(value) {
		lines := make([]string, 0, len(list))
		for _, item := range list {
			lines = append(lines, textOf(item))
		}
		return strings.Join(lines, "\n")
	}
	if isFlat(value) {
		return textOf(value)
	}
	encoded, _ := json.MarshalIndent(value, "", "  ")
	return string(encoded)
}

// dedent takes the two spaces that a show's section indents each line by off every line.
func dedent(text string) string {
	lines := strings.Split(text, "\n")
	for i, line := range lines {
		lines[i] = strings.TrimPrefix(line, "  ")
	}
	return strings.Join(lines, "\n")
}

func isEmpty(value any) bool {
	switch v := value.(type) {
	case nil:
		return true
	case string:
		return v == ""
	case []any:
		return len(v) == 0
	case *jsonObject:
		return len(v.keys) == 0
	}
	return false
}

func orNone(text string) string {
	if text == "" {
		return none
	}
	return text
}

// textOf is a flat value's text: a list of scalars joined by commas.
func textOf(value any) string {
	switch v := value.(type) {
	case nil:
		return ""
	case string:
		return v
	case json.Number:
		return v.String()
	case bool:
		if v {
			return "yes"
		}
		return "no"
	case []any:
		parts := make([]string, 0, len(v))
		for _, item := range v {
			parts = append(parts, textOf(item))
		}
		return strings.Join(parts, ", ")
	case *jsonObject:
		if isSummary(v) {
			return summaryText(v)
		}
	}
	encoded, _ := json.Marshal(value)
	return string(encoded)
}

func titleCase(key string) string {
	words := strings.ReplaceAll(key, "_", " ")
	return strings.ToUpper(words[:1]) + words[1:]
}

func decodeInto(value any, target any) error {
	encoded, err := json.Marshal(value)
	if err != nil {
		return err
	}
	return json.Unmarshal(encoded, target)
}

// valuesAt is each value at path's segments under value, reading through every list on the way.
// A segment that a value lacks adds nothing.
func valuesAt(value any, segments []string) []any {
	if len(segments) == 0 {
		return []any{value}
	}
	switch v := value.(type) {
	case []any:
		var found []any
		for _, item := range v {
			found = append(found, valuesAt(item, segments)...)
		}
		return found
	case *jsonObject:
		inner, ok := v.values[segments[0]]
		if !ok {
			return nil
		}
		return valuesAt(inner, segments[1:])
	}
	return nil
}

// resourcesIn is each resource in an answer, in the answer's order. A resource's own nested
// resources, such as an initiative's issues, stay inside it.
func resourcesIn(value any) []*jsonObject {
	switch v := value.(type) {
	case *jsonObject:
		if isResourceObject(v) {
			return []*jsonObject{v}
		}
		var found []*jsonObject
		for _, key := range v.keys {
			found = append(found, resourcesIn(v.values[key])...)
		}
		return found
	case []any:
		var found []*jsonObject
		for _, item := range v {
			found = append(found, resourcesIn(item)...)
		}
		return found
	}
	return nil
}

func isResourceObject(object *jsonObject) bool {
	for _, key := range resourceKeys {
		if _, ok := object.values[key]; !ok {
			return false
		}
	}
	return true
}

// resourceKeys are the keys the fleet library's resource shape requires, which every cut resource
// keeps, read from gofleetresources' copy of the shape.
var resourceKeys = func() []string {
	copied, err := gofleetresources.SchemaCopies.ReadFile(gofleetresources.ResourceShapeSchemaFile)
	if err != nil {
		panic(err)
	}
	var shape struct {
		Required []string `json:"required"`
	}
	if err := json.Unmarshal(copied, &shape); err != nil || len(shape.Required) == 0 {
		panic(fmt.Sprintf("gofleetresources' %s names no required key: %v", gofleetresources.ResourceShapeSchemaFile, err))
	}
	return shape.Required
}()

// jsonObject is a JSON object that keeps its keys in the answer's order, so text prints each
// selected field where the API placed it.
type jsonObject struct {
	keys   []string
	values map[string]any
}

func (o *jsonObject) MarshalJSON() ([]byte, error) {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range o.keys {
		if i > 0 {
			out.WriteByte(',')
		}
		encodedKey, _ := json.Marshal(key)
		out.Write(encodedKey)
		out.WriteByte(':')
		encoded, err := json.Marshal(o.values[key])
		if err != nil {
			return nil, err
		}
		out.Write(encoded)
	}
	out.WriteByte('}')
	return out.Bytes(), nil
}

func decodeOrdered(body []byte) (any, error) {
	decoder := json.NewDecoder(bytes.NewReader(body))
	decoder.UseNumber()
	value, err := decodeValue(decoder)
	if err != nil {
		return nil, fmt.Errorf("the API's answer is not JSON: %w", err)
	}
	return value, nil
}

func decodeValue(decoder *json.Decoder) (any, error) {
	token, err := decoder.Token()
	if err != nil {
		return nil, err
	}
	delim, ok := token.(json.Delim)
	if !ok {
		return token, nil
	}
	switch delim {
	case '{':
		object := &jsonObject{values: map[string]any{}}
		for decoder.More() {
			keyToken, err := decoder.Token()
			if err != nil {
				return nil, err
			}
			key, _ := keyToken.(string)
			value, err := decodeValue(decoder)
			if err != nil {
				return nil, err
			}
			object.keys = append(object.keys, key)
			object.values[key] = value
		}
		_, err := decoder.Token()
		return object, err
	case '[':
		list := []any{}
		for decoder.More() {
			value, err := decodeValue(decoder)
			if err != nil {
				return nil, err
			}
			list = append(list, value)
		}
		_, err := decoder.Token()
		return list, err
	}
	return nil, fmt.Errorf("unexpected %v", delim)
}
