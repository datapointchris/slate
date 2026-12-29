package cli

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strconv"

	"github.com/datapointchris/gofleetresources"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/transport"
)

// showSeveral prints each target in the order given, reading the records among them in batch reads
// of up to api.MostRecordsInABatch numbers, so each prints as its read of one prints. A number
// whose record is missing or failed to read prints its error line to stderr in its place, and the
// command exits 1 once every target has printed. Any other failure ends the command, as it would
// end the next read too.
func showSeveral(cmd *cobra.Command, client *api.Client, targets []shown, asJSON bool, changeCount int) error {
	batch, err := readBatched(cmd, client, targets, asJSON, changeCount)
	if err != nil {
		return err
	}
	var printed, failed bool
	for _, target := range targets {
		number, batched := batch.asked(target)
		if batched {
			if line, missed := batch.missed[number]; missed {
				printReadFailure(cmd, line)
				failed = true
				continue
			}
		}
		if printed && !asJSON {
			_, _ = fmt.Fprintln(cmd.OutOrStdout())
		}
		if batched {
			err = batch.show(cmd, client, target, number, changeCount, len(targets) > 1)
		} else {
			_, err = showOnce(cmd, client, target, asJSON, changeCount)
		}
		if err != nil {
			line, alone := readOfOneFailure(target, err)
			if !alone {
				return err
			}
			printReadFailure(cmd, line)
			failed, printed = true, false
			continue
		}
		printed = true
	}
	if failed {
		return exitCode(1)
	}
	return nil
}

// printReadFailure prints a target's failed read as Execute prints a command's error.
func printReadFailure(cmd *cobra.Command, line string) {
	_, _ = fmt.Fprintln(cmd.ErrOrStderr(), "error:", line)
}

// readOfOneFailure is the line naming a failed read that says nothing about the reads after it: a
// record or worklog that is not there, or one the API failed to compose. Every other failure, such
// as a refused token or no answer at all, would fail each read after it the same way.
func readOfOneFailure(target shown, err error) (string, bool) {
	var apiErr *transport.APIError
	if target.isCollection() || !errors.As(err, &apiErr) {
		return "", false
	}
	switch {
	case apiErr.NotFound() && apiErr.Message != "":
		return apiErr.Message, true
	case apiErr.StatusCode == http.StatusInternalServerError:
		return failedToRead(target, apiErr.Message), true
	}
	return "", false
}

func failedToRead(target shown, message string) string {
	subject := "record " + target.ref
	if target.isWorklog() {
		subject = "worklog " + target.ref
	}
	return fmt.Sprintf("%s failed to read: %s", subject, message)
}

// batchedRecords is what the batch reads answered, by the number each record was asked as: a
// default read and its conditions for text, or a resource for --json and --fields. missed holds
// the error line of each number that answered no record.
type batchedRecords struct {
	records       map[int]api.Record
	conditions    map[int][]api.Condition
	conditionsErr error
	resources     map[int]json.RawMessage
	missed        map[int]string
}

// asked is the number a target asks the batch for, where the batch read it.
func (b *batchedRecords) asked(target shown) (int, bool) {
	if b == nil {
		return 0, false
	}
	number, ok := batchedNumber(target)
	return number, ok
}

func (b *batchedRecords) show(cmd *cobra.Command, client *api.Client, target shown, number, changeCount int, among bool) error {
	if b.resources != nil {
		resource, ok := b.resources[number]
		if !ok {
			return fmt.Errorf("the API's batch answer left out #%d", number)
		}
		return printResourceAnswer(cmd, resource, among)
	}
	record, ok := b.records[number]
	if !ok {
		return fmt.Errorf("the API's batch answer left out #%d", number)
	}
	_, err := printRecordShown(cmd, client, target.ref, record, func() []api.Condition { return b.conditionsFor(cmd, number, record.Number) }, changeCount)
	return err
}

// conditionsFor is a record's conditions, which only its resource carries. A failed read of them
// leaves the record shown and says why, as readConditions does.
func (b *batchedRecords) conditionsFor(cmd *cobra.Command, asked, number int) []api.Condition {
	if b.conditionsErr != nil {
		_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "Warning: #%d's conditions were not read: %v\n", number, b.conditionsErr)
	}
	return b.conditions[asked]
}

// batchedNumber is the record number a target names, where a batch can read it.
func batchedNumber(target shown) (int, bool) {
	if target.isCollection() || target.isWorklog() || !isItemNumber(target.ref) {
		return 0, false
	}
	number, err := strconv.Atoi(target.ref)
	return number, err == nil
}

// readBatched reads the records that targets number, or answers nil where fewer than two do, or
// where batchUnserved finds the server serves no batch read. Each record is then read alone.
func readBatched(cmd *cobra.Command, client *api.Client, targets []shown, asJSON bool, changeCount int) (*batchedRecords, error) {
	var numbers []int
	for _, target := range targets {
		if number, ok := batchedNumber(target); ok && !slices.Contains(numbers, number) {
			numbers = append(numbers, number)
		}
	}
	if len(numbers) < 2 {
		return nil, nil
	}
	batch := &batchedRecords{missed: map[int]string{}}
	for chunk := range slices.Chunk(numbers, api.MostRecordsInABatch) {
		var err error
		if asJSON || selectsFields(cmd) {
			err = batch.readResources(cmd, client, chunk, changeCount)
		} else {
			err = batch.readRecords(cmd, client, chunk)
		}
		if batchUnserved(err) {
			return nil, nil
		}
		if err != nil {
			return nil, handleArgumentAPIError(fieldsRefusal(err))
		}
	}
	return batch, nil
}

// batchUnserved reports whether err is a server that serves no batch read: an older API, or a
// stand-in such as slatefake that answers 501 for a route its test left out. An older API answers
// the route 404, or a 422 with no code because it reads `batch` as a record number. Each of the
// batch's own 422s names its code, so a refusal surfaces rather than falling back.
func batchUnserved(err error) bool {
	var apiErr *transport.APIError
	if !errors.As(err, &apiErr) {
		return false
	}
	switch apiErr.StatusCode {
	case http.StatusNotFound, http.StatusNotImplemented:
		return true
	case http.StatusUnprocessableEntity:
		return apiErr.Code == ""
	}
	return false
}

func (b *batchedRecords) readRecords(cmd *cobra.Command, client *api.Client, numbers []int) error {
	read, err := client.GetRecords(cmd.Context(), numbers, issueZone(), nil)
	if err != nil {
		return err
	}
	if b.records == nil {
		b.records, b.conditions = map[int]api.Record{}, map[int][]api.Condition{}
	}
	for _, record := range read.Items {
		b.records[askedAs(record.AskedAs, record.Number)] = record
	}
	b.miss(read.Missing, read.Failed)
	body, err := askForResource(cmd, sendingFields("status.conditions", func(ctx context.Context) error {
		_, err := client.GetRecords(ctx, numbers, issueZone(), nil)
		return err
	}))
	if err == nil {
		err = b.keepResources(body, func(asked int, resource resourceAsked) { b.conditions[asked] = resource.Status.Conditions })
	}
	if err != nil {
		b.conditionsErr = handleAPIError(err)
	}
	return nil
}

func (b *batchedRecords) readResources(cmd *cobra.Command, client *api.Client, numbers []int, changeCount int) error {
	body, err := askForResource(cmd, sendingFields(selectedFields(cmd), func(ctx context.Context) error {
		_, err := client.GetRecords(ctx, numbers, issueZone(), changesAsked(cmd, changeCount))
		return err
	}))
	if err != nil {
		return err
	}
	if b.resources == nil {
		b.resources = map[int]json.RawMessage{}
	}
	return b.keepResources(body, func(asked int, resource resourceAsked) { b.resources[asked] = resource.raw })
}

// resourceAsked is what the CLI reads out of each resource in a batch's resource answer beside its
// bytes: the number it was asked as, and its conditions.
type resourceAsked struct {
	raw    json.RawMessage
	Status struct {
		AskedAs    *int            `json:"asked_as"`
		Conditions []api.Condition `json:"conditions"`
	} `json:"status"`
	Metadata struct {
		Identifiers map[string]json.RawMessage `json:"identifiers"`
	} `json:"metadata"`
}

// keepResources hands keep each resource in a batch's resource answer, by the number it was asked
// as, and keeps the answer's missing and failed numbers.
func (b *batchedRecords) keepResources(body json.RawMessage, keep func(int, resourceAsked)) error {
	var answer struct {
		Items   []json.RawMessage        `json:"items"`
		Missing []int                    `json:"missing"`
		Failed  []api.RecordBatchFailure `json:"failed"`
	}
	if err := json.Unmarshal(body, &answer); err != nil {
		return fmt.Errorf("decode the API's batch answer: %w", err)
	}
	for _, raw := range answer.Items {
		resource := resourceAsked{raw: raw}
		if err := json.Unmarshal(raw, &resource); err != nil {
			return fmt.Errorf("decode a record in the API's batch answer: %w", err)
		}
		number, err := strconv.Atoi(string(resource.Metadata.Identifiers[string(gofleetresources.IdentifierSlateRecord)]))
		if err != nil {
			return fmt.Errorf("a record in the API's batch answer names no number: %w", err)
		}
		keep(askedAs(resource.Status.AskedAs, number), resource)
	}
	b.miss(answer.Missing, answer.Failed)
	return nil
}

// miss keeps the line each missing or failed number prints, worded as its read of one words it.
func (b *batchedRecords) miss(missing []int, failed []api.RecordBatchFailure) {
	for _, number := range missing {
		b.missed[number] = fmt.Sprintf("record %d not found", number)
	}
	for _, failure := range failed {
		b.missed[failure.Number] = failedToRead(shown{ref: strconv.Itoa(failure.Number)}, failure.Error)
	}
}

func askedAs(asked *int, number int) int {
	if asked != nil {
		return *asked
	}
	return number
}
