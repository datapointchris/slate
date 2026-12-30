package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"github.com/datapointchris/gofleetresources"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

// A command's --json prints the API's resource answer unchanged, so client/'s generated types
// decode it: a record as its resource, a list as {"items": [...]}, a write as {"resource",
// "side_effects", "warnings"}, and a view with each whole record it embeds under "resource".
// docs/records.md gives each shape.
const (
	resourceJSONHelp        = "Output the record as its resource, as JSON to stdout"
	resourceListJSONHelp    = `Output {"items": [<resource>, ...]} as JSON to stdout`
	writtenResourceJSONHelp = `Output {"resource", "side_effects", "warnings"}, the record written as its resource, as JSON to stdout`
)

// askForResource sends what send sends, asking for the resource media type, and answers the
// API's body unchanged. An API older than the resource answers fails it.
func askForResource(cmd *cobra.Command, send func(context.Context) error) (json.RawMessage, error) {
	ctx, answer := transport.AskForResource(cmd.Context())
	if err := send(ctx); err != nil {
		return nil, err
	}
	return answer.Body, nil
}

// printResource prints the resource answer of the read that send sends. Under --fields the read
// asks for those fields alone, and without --json it prints them as text.
func printResource(cmd *cobra.Command, send func(context.Context) error) error {
	fields := selectedFields(cmd)
	body, err := askForResource(cmd, sendingFields(fields, send))
	if err != nil {
		return handleArgumentAPIError(fieldsRefusal(err))
	}
	return printResourceAnswer(cmd, body, false)
}

// printResourceAnswer prints a resource answer as --json and --fields ask: the JSON indented, or
// the fields selected as text. among says that the answer prints beside other records' answers,
// so one selected path's value keeps its record's heading.
func printResourceAnswer(cmd *cobra.Command, body json.RawMessage, among bool) error {
	fields := selectedFields(cmd)
	if fields == "" || asksForJSON(cmd) {
		return printBody(cmd.OutOrStdout(), body)
	}
	changes := cmd.Flags().Lookup("changes") != nil && cmd.Flags().Changed("changes")
	return printSelectedResources(cmd.OutOrStdout(), body, fields, changes, among, time.Now())
}

// printWrittenResource prints the resource answer of the write that send sends, as reportWrite
// prints a write: each warning to stderr, so a script reading the JSON still shows them.
func printWrittenResource(cmd *cobra.Command, send func(context.Context) error) error {
	body, err := askForResource(cmd, send)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	written, err := readWritten(body)
	if err != nil {
		return err
	}
	return printWritten(cmd, body, written)
}

// The paths that an edit's text prints or checks against what it sent, by kind. Each is stored on
// the record, so the API composes no score, readiness or estimate to answer them.
const (
	issueLineFields        = "spec.title,status.state"
	editedIssueFields      = issueLineFields + ",spec.tags,spec.initiative,status.pursuits"
	editedInitiativeFields = "spec.title,status.state,spec.tags,spec.not_planned_steps,spec.pursuits"
	editedIdeaFields       = "spec.title,spec.tags,spec.pursuits"
)

// cutResource sends the read or the edit that send sends, asking for its resource cut to fields,
// and decodes that answer into T. A key the cut leaves out decodes as its zero value. An API older
// than `fields` on a write answers the whole resource, which decodes the same.
func cutResource[T any](cmd *cobra.Command, fields string, send func(context.Context) error) (T, error) {
	var answer T
	body, err := askForResource(cmd, sendingFields(fields, send))
	if err != nil {
		return answer, err
	}
	if err := json.Unmarshal(body, &answer); err != nil {
		return answer, fmt.Errorf("decode the API's resource answer: %w", err)
	}
	return answer, nil
}

// readIssueResource reads the issue that ref names as its resource, cut to fields. A write that
// checks the issue first names only the paths it checks, so the API composes none of its scores,
// readiness or estimate. metadata.identifiers answers in every cut, so the number always does.
func readIssueResource(cmd *cobra.Command, client *api.Client, ref, fields string) (api.IssueResource, error) {
	return cutResource[api.IssueResource](cmd, fields, func(ctx context.Context) error {
		_, err := client.GetIssue(ctx, ref, issueZone(), nil)
		return err
	})
}

// readInitiativeResource is readIssueResource for an initiative, whose whole read composes every
// issue it holds.
func readInitiativeResource(cmd *cobra.Command, client *api.Client, ref, fields string) (api.InitiativeResource, error) {
	return cutResource[api.InitiativeResource](cmd, fields, func(ctx context.Context) error {
		_, err := client.GetInitiative(ctx, ref, nil)
		return err
	})
}

// readIdeaResource is readIssueResource for an idea.
func readIdeaResource(cmd *cobra.Command, client *api.Client, ref, fields string) (api.IdeaResource, error) {
	return cutResource[api.IdeaResource](cmd, fields, func(ctx context.Context) error {
		_, err := client.GetIdea(ctx, ref, nil)
		return err
	})
}

// writtenResource is what the CLI reads out of a write's resource answer beside printing it.
type writtenResource struct {
	Resource struct {
		Metadata api.ResourceMetadata `json:"metadata"`
	} `json:"resource"`
	Warnings []api.WriteEffect `json:"warnings"`
}

// number is the number of the record written, or 0 for a worklog.
func (w writtenResource) number() int { return recordNumber(w.Resource.Metadata) }

// recordNumber is the number of the record that metadata belongs to, or 0 for a worklog.
func recordNumber(metadata api.ResourceMetadata) int {
	if n := metadata.Identifiers.SlateRecord; n != nil {
		return *n
	}
	return 0
}

func readWritten(body json.RawMessage) (writtenResource, error) {
	var written writtenResource
	if err := json.Unmarshal(body, &written); err != nil {
		return writtenResource{}, fmt.Errorf("decode the API's write answer: %w", err)
	}
	return written, nil
}

func printWritten(cmd *cobra.Command, body json.RawMessage, written writtenResource) error {
	for _, warning := range written.Warnings {
		_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "Warning: "+warning.Message)
	}
	return printBody(cmd.OutOrStdout(), body)
}

// readConditions reads a record's conditions from its resource, which only the resource carries.
func readConditions(cmd *cobra.Command, client *api.Client, number int) []api.Condition {
	return readResourceConditions(cmd, "#"+strconv.Itoa(number), func(ctx context.Context) error {
		_, err := client.GetRecord(ctx, strconv.Itoa(number), issueZone(), nil)
		return err
	})
}

// readWorklogConditions reads a worklog's conditions from its resource.
func readWorklogConditions(cmd *cobra.Command, client *api.Client, name string) []api.Condition {
	return readResourceConditions(cmd, name, func(ctx context.Context) error {
		_, err := client.GetWorklog(ctx, name)
		return err
	})
}

// readResourceConditions reads the conditions of the resource that send reads. They are one line of the
// show, so a failed read leaves the record shown and says why.
func readResourceConditions(cmd *cobra.Command, named string, send func(context.Context) error) []api.Condition {
	body, err := askForResource(cmd, send)
	var resource struct {
		Status struct {
			Conditions []api.Condition `json:"conditions"`
		} `json:"status"`
	}
	if err == nil {
		err = json.Unmarshal(body, &resource)
	}
	if err != nil {
		_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "Warning: %s's conditions were not read: %v\n", named, handleAPIError(err))
		return nil
	}
	return resource.Status.Conditions
}

// conditionsLine prints each condition as its type, a mark and its reason, then its message. ✓ is
// True, ✗ is False away from its normal, and – is False at its normal. A condition away from its
// normal is yellow. Each type's normal is the library schema's `x-normal`, as gofleetresources
// generates it.
func conditionsLine(p gotermstyle.Palette, conditions []api.Condition) string {
	parts := make([]string, 0, len(conditions))
	for _, condition := range conditions {
		definition, known := gofleetresources.LookupConditionType(gofleetresources.ConditionType(condition.Type))
		normal := api.ConditionStatus(definition.Normal)
		mark := "–"
		switch {
		case condition.Status == "True":
			mark = "✓"
		case !known || condition.Status != normal:
			mark = "✗"
		}
		part := fmt.Sprintf("%s %s %s", condition.Type, mark, condition.Reason)
		if message := strValue(condition.Message); message != "" {
			part += " (" + message + ")"
		}
		if known && condition.Status != normal {
			part = p.Yellow(part)
		}
		parts = append(parts, part)
	}
	return strings.Join(parts, " · ")
}

// printBody writes the API's JSON indented, keeping its keys in the API's order.
func printBody(out io.Writer, body json.RawMessage) error {
	var indented bytes.Buffer
	if err := json.Indent(&indented, body, "", "  "); err != nil {
		return fmt.Errorf("the API's resource answer is not JSON: %w", err)
	}
	indented.WriteByte('\n')
	_, err := indented.WriteTo(out)
	return err
}
