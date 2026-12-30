package cli

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"
)

// storedArtifact keeps each version an artifacts write sends, as the API does: a repeat of the
// newest bytes and type writes nothing and warns.
type storedArtifact struct {
	slateclient.StrictServerInterface
	mu       sync.Mutex
	versions []slateclient.ArtifactVersionSummary
	bytes    [][]byte
	// tagsSent is the If-None-Match each content read sent.
	tagsSent []string
	// gzippedByEdge answers each content read as an edge such as Cloudflare does by default, for
	// a client that accepts gzip: compressed, with its ETag weakened.
	gzippedByEdge bool
}

func (s *storedArtifact) artifact(record, name string) slateclient.Artifact {
	return slateclient.Artifact{Address: record + "/" + name, Name: name, Versions: append([]slateclient.ArtifactVersionSummary(nil), s.versions...)}
}

func (s *storedArtifact) ArtifactsWrite(ctx context.Context, r slateclient.ArtifactsWriteRequestObject) (slateclient.ArtifactsWriteResponseObject, error) {
	content, err := io.ReadAll(r.Body)
	if err != nil {
		return nil, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	sum := sha256.Sum256(content)
	digest := "sha256:" + hex.EncodeToString(sum[:])
	contentType := slatefake.RequestHeader(ctx).Get("Content-Type")
	written := slateclient.ArtifactsWrite200JSONResponse{SideEffects: []slateclient.WriteEffect{}, Warnings: []slateclient.WriteEffect{}}
	if n := len(s.versions); n > 0 && s.versions[n-1].ContentDigest == digest && s.versions[n-1].ContentType == contentType {
		written.Warnings = append(written.Warnings, slateclient.WriteEffect{Code: "artifact_unchanged", Message: "already holds exactly these bytes"})
	} else {
		s.versions = append(s.versions, slateclient.ArtifactVersionSummary{
			Version: n + 1, ContentType: contentType, ByteCount: len(content), ContentDigest: digest, BuiltTo: r.Params.BuiltTo,
			WrittenBy: "river", WrittenTS: time.Date(2026, 12, 30, 12, 0, 0, 0, time.UTC),
		})
		s.bytes = append(s.bytes, content)
	}
	written.Artifact = s.artifact(r.Record, r.Name)
	return written, nil
}

func (s *storedArtifact) ArtifactsRead(_ context.Context, r slateclient.ArtifactsReadRequestObject) (slateclient.ArtifactsReadResponseObject, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slateclient.ArtifactsRead200JSONResponse(s.artifact(r.Record, r.Name)), nil
}

func (s *storedArtifact) ArtifactsReadContent(ctx context.Context, r slateclient.ArtifactsReadContentRequestObject) (slateclient.ArtifactsReadContentResponseObject, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	header := slatefake.RequestHeader(ctx)
	s.tagsSent = append(s.tagsSent, header.Get("If-None-Match"))
	held := s.versions[r.Version-1]
	gzipped := s.gzippedByEdge && strings.Contains(header.Get("Accept-Encoding"), "gzip")
	return taggedContent{held, s.bytes[r.Version-1], gzipped}, nil
}

// taggedContent answers a version's bytes under its own type, tagged with its digest, as the API
// does, or as an edge that gzipped them passes them on.
type taggedContent struct {
	version slateclient.ArtifactVersionSummary
	content []byte
	gzipped bool
}

func (c taggedContent) VisitArtifactsReadContentResponse(w http.ResponseWriter) error {
	w.Header().Set("Content-Type", c.version.ContentType)
	if !c.gzipped {
		w.Header().Set("ETag", `"`+c.version.ContentDigest+`"`)
		w.WriteHeader(http.StatusOK)
		_, err := w.Write(c.content)
		return err
	}
	w.Header().Set("ETag", `W/"`+c.version.ContentDigest+`"`)
	w.Header().Set("Content-Encoding", "gzip")
	w.WriteHeader(http.StatusOK)
	compressor := gzip.NewWriter(w)
	if _, err := compressor.Write(c.content); err != nil {
		return err
	}
	return compressor.Close()
}

// Two PNGs written under one name read back byte for byte at their versions, a repeat of the
// first writes nothing, and no read of the bytes is kept for revalidation.
func TestArtifactsWriteAndGetCarryEachVersionsBytesWhole(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	stored := &storedArtifact{}
	handToken(t, slatefake.Serve(t, stored).URL, "person-token")
	dir := t.TempDir()
	first, second := filepath.Join(dir, "first.png"), filepath.Join(dir, "second.png")
	for _, path := range []string{first, second} {
		content := make([]byte, 600<<10)
		_, _ = rand.Read(content)
		if err := os.WriteFile(path, content, 0o600); err != nil {
			t.Fatal(err)
		}
	}

	wrote, _, writeErr := runCapturing(t, "artifacts", "write", "412", "sketch", "--file", first)
	_, warned, repeatErr := runCapturing(t, "artifacts", "write", "412", "sketch", "--file", first)
	built, _, builtErr := runCapturing(t, "artifacts", "write", "412", "sketch", "--file", second, "--built-to", "412/sketch@1")
	gotFirst, gotNewest := filepath.Join(dir, "got-first.png"), filepath.Join(dir, "got-newest.png")
	_, _, getErr := runCapturing(t, "artifacts", "get", "412", "sketch", "--version", "1", "--out", gotFirst)
	_, _, againErr := runCapturing(t, "artifacts", "get", "412", "sketch", "--version", "1", "--out", gotFirst)
	_, _, newestErr := runCapturing(t, "artifacts", "get", "412", "sketch", "--out", gotNewest)
	if err := errors.Join(writeErr, repeatErr, builtErr, getErr, againErr, newestErr); err != nil {
		t.Fatal(err)
	}

	if !strings.HasPrefix(wrote, "Wrote 412/sketch version 1, image/png, 600.0 KiB, sha256:") {
		t.Errorf("the first write printed %q, want its address, version, type, size and digest", wrote)
	}
	if !strings.Contains(warned, "already holds exactly these bytes") || len(stored.versions) != 2 {
		t.Errorf("the repeat warned %q and the API holds %d versions, want a warning and a version for each distinct file", warned, len(stored.versions))
	}
	if !strings.Contains(built, "Wrote 412/sketch version 2") || !strings.Contains(built, "built to 412/sketch@1") {
		t.Errorf("the second file printed %q, want version 2 built to 412/sketch@1", built)
	}
	for got, want := range map[string]string{gotFirst: first, gotNewest: second} {
		read, sent := mustRead(t, got), mustRead(t, want)
		if !bytes.Equal(read, sent) {
			t.Errorf("%s holds %d bytes that differ from the %d that %s sent", got, len(read), len(sent), want)
		}
	}
	for _, tag := range stored.tagsSent {
		if tag != "" {
			t.Errorf("a content read sent If-None-Match %q, want none: the answer store keeps no artifact bytes", tag)
		}
	}
}

// `slate artifacts get` of an SVG sketch through slate.ichrisbirch.com's Cloudflare edge, which
// gzips a compressible type for a client that accepts gzip and weakens the ETag to W/"sha256:…".
func TestArtifactsGetOfAnSVGThatTheEdgeGzippedWritesItsBytes(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	stored := &storedArtifact{gzippedByEdge: true}
	handToken(t, slatefake.Serve(t, stored).URL, "person-token")
	dir := t.TempDir()
	sketch, got := filepath.Join(dir, "sketch.svg"), filepath.Join(dir, "got.svg")
	svg := []byte(`<svg xmlns="http://www.w3.org/2000/svg">` + strings.Repeat(`<rect width="10" height="10"/>`, 400) + `</svg>`)
	if err := os.WriteFile(sketch, svg, 0o600); err != nil {
		t.Fatal(err)
	}

	_, _, writeErr := runCapturing(t, "artifacts", "write", "412", "sketch", "--file", sketch)
	_, _, getErr := runCapturing(t, "artifacts", "get", "412", "sketch", "--out", got)
	if err := errors.Join(writeErr, getErr); err != nil {
		t.Fatal(err)
	}
	if read := mustRead(t, got); !bytes.Equal(read, svg) {
		t.Errorf("%s holds %d bytes that differ from the %d the sketch sent", got, len(read), len(svg))
	}
}

func mustRead(t *testing.T, path string) []byte {
	t.Helper()
	content, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return content
}
