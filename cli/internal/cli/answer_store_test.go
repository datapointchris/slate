package cli

import (
	"context"
	"errors"
	"net/http"
	"slices"
	"strings"
	"sync"
	"testing"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"
)

// taggedAnswers serves the recorded records under a tag, and answers 304 to a read that sends the
// tag back.
type taggedAnswers struct {
	recordedAnswers
	tag  string
	mu   sync.Mutex
	sent []string
}

func (a *taggedAnswers) RecordsReadOne(ctx context.Context, r slateclient.RecordsReadOneRequestObject) (slateclient.RecordsReadOneResponseObject, error) {
	sent := slatefake.RequestHeader(ctx).Get("If-None-Match")
	a.mu.Lock()
	a.sent = append(a.sent, sent)
	a.mu.Unlock()
	if sent == a.tag {
		return notModified(a.tag), nil
	}
	answer, err := a.recordedAnswers.RecordsReadOne(ctx, r)
	return taggedRecord{answer, a.tag}, err
}

type taggedRecord struct {
	slateclient.RecordsReadOneResponseObject
	tag string
}

func (t taggedRecord) VisitRecordsReadOneResponse(w http.ResponseWriter) error {
	w.Header().Set("ETag", t.tag)
	return t.RecordsReadOneResponseObject.VisitRecordsReadOneResponse(w)
}

type notModified string

func (n notModified) VisitRecordsReadOneResponse(w http.ResponseWriter) error {
	w.Header().Set("ETag", string(n))
	w.WriteHeader(http.StatusNotModified)
	return nil
}

// A second `slate show <n> --json` revalidates the answer kept on disk and prints the same output
// on a 304, and another login never reads that entry.
func TestASecondShowRevalidatesFromDiskAndAnotherLoginNeverReadsIt(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	answers := &taggedAnswers{recordedAnswers: readRecordedAnswers(t), tag: `W/"v0.90.0.1.12.9"`}
	server := slatefake.Serve(t, answers)
	name := recorded[struct{ Name string }](answers.recordedAnswers, "GET /records/{number} issue").Name
	number := strings.TrimPrefix(name, "slate/records/")

	handToken(t, server.URL, "first-login")
	first, _, firstErr := runCapturing(t, "show", number, "--json")
	second, _, secondErr := runCapturing(t, "show", number, "--json")
	handToken(t, server.URL, "second-login")
	other, _, otherErr := runCapturing(t, "show", number, "--json")

	if err := errors.Join(firstErr, secondErr, otherErr); err != nil {
		t.Fatal(err)
	}
	if want := []string{"", answers.tag, ""}; !slices.Equal(answers.sent, want) {
		t.Errorf("the reads sent If-None-Match %q, want %q: the second revalidates, and the other login sends none", answers.sent, want)
	}
	if first == "" || second != first || other != first {
		t.Errorf("show %s --json printed %q, then %q on the 304, then %q under another login; want the same output each time", number, first, second, other)
	}
}
