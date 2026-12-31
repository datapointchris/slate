package cli

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"
)

// artifactShelf answers the artifact reads over the artifacts a test puts on it, listed in the
// order it put them, as the API lists them: the record's own, then each issue's, each by name.
type artifactShelf struct {
	slateclient.StrictServerInterface
	mu           sync.Mutex
	held         []*shelvedArtifact
	contentReads []string
}

type shelvedArtifact struct {
	record     slateclient.RecordSummary
	initiative int
	name       string
	versions   []slateclient.ArtifactVersionSummary
	bytes      [][]byte
}

func (a *shelvedArtifact) address() string { return fmt.Sprintf("%d/%s", a.record.Number, a.name) }

// put writes the next version of record's artifact name, which sits under initiative.
func (s *artifactShelf) put(record slateclient.RecordSummary, initiative int, name, contentType, content, builtTo string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var artifact *shelvedArtifact
	for _, held := range s.held {
		if held.record.Number == record.Number && held.name == name {
			artifact = held
		}
	}
	if artifact == nil {
		artifact = &shelvedArtifact{record: record, initiative: initiative, name: name}
		s.held = append(s.held, artifact)
	}
	version := slateclient.ArtifactVersionSummary{
		Version: len(artifact.versions) + 1, ContentType: contentType, ByteCount: len(content),
		ContentDigest: sha256Digest([]byte(content)), WrittenBy: "river", WrittenTS: time.Date(2026, 12, 30, 12, 0, 0, 0, time.UTC),
	}
	if builtTo != "" {
		version.BuiltTo = &builtTo
	}
	artifact.versions = append(artifact.versions, version)
	artifact.bytes = append(artifact.bytes, []byte(content))
}

func (s *artifactShelf) find(record, name string) *shelvedArtifact {
	for _, held := range s.held {
		if strconv.Itoa(held.record.Number) == record && held.name == name {
			return held
		}
	}
	return nil
}

func (s *artifactShelf) ArtifactsReadMany(_ context.Context, r slateclient.ArtifactsReadManyRequestObject) (slateclient.ArtifactsReadManyResponseObject, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	withIssues := r.Params.WithIssues != nil && *r.Params.WithIssues
	listed := slateclient.ArtifactsReadMany200JSONResponse{}
	for _, held := range s.held {
		if strconv.Itoa(held.record.Number) != r.Params.Record && (!withIssues || strconv.Itoa(held.initiative) != r.Params.Record) {
			continue
		}
		listed = append(listed, slateclient.ListedArtifact{
			Address: held.address(), Name: held.name, RecordNumber: held.record.Number, Record: held.record,
			Latest: held.versions[len(held.versions)-1],
		})
	}
	return listed, nil
}

func (s *artifactShelf) ArtifactsRead(_ context.Context, r slateclient.ArtifactsReadRequestObject) (slateclient.ArtifactsReadResponseObject, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	held := s.find(r.Record, r.Name)
	if held == nil {
		return artifactNotFound{"record " + r.Record + " not found"}, nil
	}
	return slateclient.ArtifactsRead200JSONResponse{Address: held.address(), Name: held.name, Record: held.record, Versions: held.versions}, nil
}

func (s *artifactShelf) ArtifactsReadContent(_ context.Context, r slateclient.ArtifactsReadContentRequestObject) (slateclient.ArtifactsReadContentResponseObject, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	held := s.find(r.Record, r.Name)
	s.contentReads = append(s.contentReads, fmt.Sprintf("%s@%d", held.address(), r.Version))
	return taggedContent{held.versions[r.Version-1], held.bytes[r.Version-1], false}, nil
}

// artifactNotFound answers as the API does for an artifact on a deleted record.
type artifactNotFound struct{ message string }

func (a artifactNotFound) VisitArtifactsReadResponse(w http.ResponseWriter) error {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusNotFound)
	return json.NewEncoder(w).Encode(map[string]string{"error": "Not Found", "message": a.message})
}

// drawnRow is one row of the page, split at its two cells.
type drawnRow struct{ source, builds string }

func drawnRows(page string) []drawnRow {
	var rows []drawnRow
	for _, row := range strings.Split(page, `<section class="row">`)[1:] {
		source, builds, _ := strings.Cut(row, `<div class="builds">`)
		rows = append(rows, drawnRow{source, builds})
	}
	return rows
}

func rowOf(t *testing.T, rows []drawnRow, source string) drawnRow {
	t.Helper()
	for _, row := range rows {
		if strings.Contains(row.source, `<p class="label">`+source+`</p>`) {
			return row
		}
	}
	t.Fatalf("no row of the page sets %s on its left", source)
	return drawnRow{}
}

// openArtifacts runs `slate artifacts open` and reads the page whose path it printed.
func openArtifacts(t *testing.T, args ...string) string {
	t.Helper()
	printed, _, err := runCapturing(t, append([]string{"artifacts", "open"}, args...)...)
	if err != nil {
		t.Fatal(err)
	}
	return string(mustRead(t, strings.TrimSpace(printed)))
}

// `slate artifacts open 6649 --with-issues` over initiative 6649's sketches and issue 6655's
// screenshots, run twice, then again after the plan page's sketch gains a second version.
func TestArtifactsOpenSetsEachScreenshotBesideTheVersionItWasBuiltTo(t *testing.T) {
	cache := t.TempDir()
	t.Setenv("XDG_CACHE_HOME", cache)
	var opened []string
	openInBrowser = func(path string) error { opened = append(opened, path); return nil }
	t.Cleanup(func() { openInBrowser = openQuietly })
	initiative := slateclient.RecordSummary{Kind: "initiative", Number: 6649, Title: "producer's plan and gear pages"}
	issue := slateclient.RecordSummary{Kind: "issue", Number: 6655, Title: "Build the plan page"}
	shelf := &artifactShelf{}
	shelf.put(initiative, 6649, "sketch-gear-item-page", "image/png", "gear item sketch", "")
	shelf.put(initiative, 6649, "sketch-gear-item-page-source", "text/html; charset=utf-8", "<p>gear</p><script>parent.document.title = 1</script>", "")
	shelf.put(initiative, 6649, "sketch-shell-and-plan-page", "image/png", "plan sketch", "")
	shelf.put(issue, 6649, "built-from-a-deleted-sketch", "image/png", "home screenshot", "6600/sketch-home-page@1")
	shelf.put(issue, 6649, "built-plan-page", "image/png", "plan screenshot", "6649/sketch-shell-and-plan-page@1")
	handToken(t, slatefake.Serve(t, shelf).URL, "person-token")

	first := openArtifacts(t, "6649", "--with-issues")
	readByFirst := len(shelf.contentReads)
	second := openArtifacts(t, "6649", "--with-issues")
	readBySecond := len(shelf.contentReads) - readByFirst
	shelf.put(initiative, 6649, "sketch-shell-and-plan-page", "image/png", "plan sketch, second pass", "")
	third := openArtifacts(t, "6649", "--with-issues")

	page := filepath.Join(cache, "slate", "artifacts", "6649", "index.html")
	if len(opened) != 3 || opened[0] != page {
		t.Errorf("the browser was handed %v, want %s once a run", opened, page)
	}
	if readByFirst != 5 || readBySecond != 0 {
		t.Errorf("the first run read %d versions' bytes and the second %d, want 5 then none: the cache keeps each by its digest", readByFirst, readBySecond)
	}
	if got := shelf.contentReads[len(shelf.contentReads)-1]; len(shelf.contentReads) != 6 || got != "6649/sketch-shell-and-plan-page@2" {
		t.Errorf("the third run read %v, want only the sketch's new version", shelf.contentReads[readByFirst:])
	}
	if first != second {
		t.Errorf("a second run over the same artifacts drew another page")
	}
	rows := drawnRows(first)
	if len(rows) != 4 {
		t.Errorf("the page drew %d rows, want 4: the plan pair, the deleted sketch, and two sketches no screenshot names", len(rows))
	}
	plan := rowOf(t, rows, "6649/sketch-shell-and-plan-page v1")
	if !strings.Contains(plan.builds, `<p class="label">6655/built-plan-page v1</p>`) || strings.Contains(plan.source, "newer version") {
		t.Errorf("the plan sketch's row holds %q beside it, want 6655/built-plan-page v1 and no newer version", plan.builds)
	}
	if !strings.Contains(plan.source, `src="sketch-shell-and-plan-page/1.png"`) {
		t.Errorf("the plan sketch's cell is %q, want its kept PNG drawn inline", plan.source)
	}
	for _, unnamed := range []string{"6649/sketch-gear-item-page v1", "6649/sketch-gear-item-page-source v1"} {
		if row := rowOf(t, rows, unnamed); !strings.Contains(row.builds, "no screenshot names it yet") {
			t.Errorf("%s has %q beside it, want no screenshot names it yet", unnamed, row.builds)
		}
	}
	source := rowOf(t, rows, "6649/sketch-gear-item-page-source v1").source
	if !strings.Contains(source, `<iframe sandbox="allow-scripts" src="sketch-gear-item-page-source/1.html"`) || strings.Contains(first, "allow-same-origin") {
		t.Errorf("the HTML source's cell is %q, want it framed in a sandbox that allows scripts and never the page's origin", source)
	}
	gone := rowOf(t, rows, "6600/sketch-home-page v1")
	if !strings.Contains(gone.source, "the source is gone") || strings.Contains(gone.source, "<img") ||
		!strings.Contains(gone.builds, `<p class="label">6655/built-from-a-deleted-sketch v1</p>`) {
		t.Errorf("the deleted sketch's row is %+v, want its address, no image, and the screenshot built to it", gone)
	}

	again := drawnRows(third)
	stale := rowOf(t, again, "6649/sketch-shell-and-plan-page v1")
	if !strings.Contains(stale.source, "a newer version, v2, exists") || !strings.Contains(stale.builds, "6655/built-plan-page v1") {
		t.Errorf("after the sketch's second version its first's row is %+v, want the screenshot still beside v1 and a note naming v2", stale)
	}
	if fresh := rowOf(t, again, "6649/sketch-shell-and-plan-page v2"); !strings.Contains(fresh.builds, "no screenshot names it yet") {
		t.Errorf("the sketch's second version has %q beside it, want no screenshot names it yet", fresh.builds)
	}
}

func TestArtifactsOpenOfARecordWithNoArtifactsOpensNothing(t *testing.T) {
	cache := t.TempDir()
	t.Setenv("XDG_CACHE_HOME", cache)
	var opened []string
	openInBrowser = func(path string) error { opened = append(opened, path); return nil }
	t.Cleanup(func() { openInBrowser = openQuietly })
	handToken(t, slatefake.Serve(t, &artifactShelf{}).URL, "person-token")

	printed, _, err := runCapturing(t, "artifacts", "open", "7001")
	if err != nil {
		t.Fatal(err)
	}
	if printed != "No artifacts.\n" || len(opened) != 0 {
		t.Errorf("printed %q and opened %v, want No artifacts. and nothing opened", printed, opened)
	}
	if _, err := os.Stat(filepath.Join(cache, "slate", "artifacts")); !os.IsNotExist(err) {
		t.Errorf("the cache holds a page or a file for a record with no artifacts")
	}
}
