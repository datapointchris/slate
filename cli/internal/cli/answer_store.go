package cli

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/datapointchris/goclilogin"
	"golang.org/x/oauth2"

	"github.com/datapointchris/slate/cli/internal/config"
)

// answerStoreBound is how many bytes of answers the store keeps. docs/cli-answer-store.md gives
// the measurement behind it.
const answerStoreBound int64 = 256 << 20

// revalidating answers a read from the store wherever the API says the kept answer is current. A
// read sends the tag of the answer kept for it as If-None-Match. A 304 then answers the kept body
// as a 200, under the 304's headers laid over the kept ones, such as Slate-Feed-Cursor. A 200 with
// an ETag replaces what is kept, and an answer with no ETag is never kept. A store that cannot be
// read or written is skipped, and the request goes out plain.
type revalidating struct {
	store answerStore
	login answerLogin
	next  http.RoundTripper
}

func (t revalidating) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.Method != http.MethodGet || req.Header.Get("If-None-Match") != "" || readsArtifactBytes(req) {
		return t.next.RoundTrip(req)
	}
	// The token the login is read from is the one the request is about to send, so a failure
	// here is the failure the request would meet.
	login, err := t.login()
	if err != nil {
		return nil, err
	}
	if login == "" {
		return t.next.RoundTrip(req)
	}
	key := answerKey(req, login)
	kept, found := t.store.open(key)
	if !found {
		return t.sendPlain(req, key)
	}
	tagged := req.Clone(req.Context())
	tagged.Header.Set("If-None-Match", kept.Tag)
	resp, err := t.next.RoundTrip(tagged)
	if err != nil || resp.StatusCode != http.StatusNotModified {
		kept.close()
		return t.keeping(key, req, resp), err
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	_ = resp.Body.Close()
	body, err := kept.body()
	if err != nil {
		// The kept body is gone or cut short, so the 304 has nothing to answer with.
		return t.sendPlain(req, key)
	}
	t.store.used(key)
	return answerFromKept(req, kept.Header, resp, body), nil
}

// readsArtifactBytes is a read of one artifact version's bytes. The store keeps none, because a
// version's bytes can be megabytes, and keeping them would push out the JSON answers it is for.
func readsArtifactBytes(req *http.Request) bool {
	return strings.Contains(req.URL.Path, "/api/v1/artifacts/") && strings.HasSuffix(req.URL.Path, "/content")
}

func (t revalidating) sendPlain(req *http.Request, key string) (*http.Response, error) {
	resp, err := t.next.RoundTrip(req)
	return t.keeping(key, req, resp), err
}

// keeping is resp with its body kept under key once it has been read whole, where it is a 200
// that carries an ETag.
func (t revalidating) keeping(key string, req *http.Request, resp *http.Response) *http.Response {
	if t.store.dir == "" || resp == nil || resp.StatusCode != http.StatusOK || resp.Header.Get("ETag") == "" {
		return resp
	}
	head := answerHead{Tag: resp.Header.Get("ETag"), URL: req.URL.String(), Header: resp.Header.Clone()}
	resp.Body = &keepingBody{ReadCloser: resp.Body, limit: t.store.bound, finish: func(body []byte) {
		head.Size = len(body)
		t.store.keep(key, head, body)
	}}
	return resp
}

// answerFromKept is the 200 that a 304 stands for: the kept body, under the kept header with the
// 304's laid over it.
func answerFromKept(req *http.Request, kept http.Header, notModified *http.Response, body []byte) *http.Response {
	header := kept.Clone()
	if header == nil {
		header = http.Header{}
	}
	for name, values := range notModified.Header {
		header[name] = values
	}
	header.Del("Content-Length")
	return &http.Response{
		Status:        "200 OK",
		StatusCode:    http.StatusOK,
		Proto:         notModified.Proto,
		ProtoMajor:    notModified.ProtoMajor,
		ProtoMinor:    notModified.ProtoMinor,
		Header:        header,
		Body:          io.NopCloser(bytes.NewReader(body)),
		ContentLength: int64(len(body)),
		Request:       req,
		TLS:           notModified.TLS,
	}
}

// keepingBody passes an answer's body through, and hands finish the whole body once the reader
// reaches its end, so an answer cut short is never kept. A body past limit is not kept.
type keepingBody struct {
	io.ReadCloser
	read   bytes.Buffer
	limit  int64
	finish func(body []byte)
}

func (b *keepingBody) Read(p []byte) (int, error) {
	n, err := b.ReadCloser.Read(p)
	if b.finish == nil {
		return n, err
	}
	b.read.Write(p[:n])
	switch {
	case int64(b.read.Len()) > b.limit:
		b.finish, b.read = nil, bytes.Buffer{}
	case errors.Is(err, io.EOF):
		b.finish(b.read.Bytes())
		b.finish = nil
	}
	return n, err
}

// answerKey names the entry a read is kept under. It holds every header the request carries here,
// so a header the CLI starts sending, as Accept chooses between a resource and plain JSON, keys
// apart what it selects. The headers set below the store, the bearer token, the trace, the
// baggage and the user agent, select no answer to a GET, and the login stands for the token.
func answerKey(req *http.Request, login string) string {
	sum := sha256.New()
	part := func(s string) {
		sum.Write([]byte(s))
		sum.Write([]byte{0})
	}
	part(req.Method)
	part(req.URL.String())
	part(login)
	for _, name := range slices.Sorted(maps.Keys(req.Header)) {
		part("header " + name)
		for _, value := range req.Header[name] {
			part("value " + value)
		}
	}
	return hex.EncodeToString(sum.Sum(nil))
}

// answerLogin names the credential a request goes out under, so an answer kept for one login is
// never read under another. It is "" where the credential names nobody, and the store is skipped.
type answerLogin func() (string, error)

// loginKey is the login for each credential path: the token_command that hands the token, the
// service's client, or the person's stored login as issuer, client ID and the token's subject.
func loginKey(d goclilogin.Deployment, source oauth2.TokenSource) answerLogin {
	switch {
	case d.HandsTokens():
		key := "token_command\x00" + strings.Join(d.TokenCommand.Argv(), "\x00")
		return func() (string, error) { return key, nil }
	case config.IsService():
		key := "service\x00" + d.Issuer.Value + "\x00" + d.ClientID.Value
		return func() (string, error) { return key, nil }
	}
	return func() (string, error) {
		token, err := source.Token()
		if err != nil {
			return "", err
		}
		subject := tokenSubject(token.AccessToken)
		if subject == "" {
			return "", nil
		}
		return "person\x00" + d.Issuer.Value + "\x00" + d.ClientID.Value + "\x00" + subject, nil
	}
}

// tokenSubject is the sub claim of an RFC 9068 access token, read unverified, or "" where the
// token is no JWT. The API verifies the token, and the store needs only to tell logins apart.
func tokenSubject(accessToken string) string {
	parts := strings.Split(accessToken, ".")
	if len(parts) != 3 {
		return ""
	}
	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return ""
	}
	var claims struct {
		Sub string `json:"sub"`
	}
	if json.Unmarshal(payload, &claims) != nil {
		return ""
	}
	return claims.Sub
}

// answerStore keeps each tagged answer as one file named for its key, in a directory only its
// owner reads. Each file is written whole and renamed into place, so a reader never meets half of
// one. Past its bound, the entries read longest ago leave first.
type answerStore struct {
	dir   string
	bound int64
}

// answerHead is the first line of an entry. The body follows it, Size bytes long.
type answerHead struct {
	Tag    string      `json:"tag"`
	URL    string      `json:"url"`
	Header http.Header `json:"header"`
	Size   int         `json:"size"`
}

// keptAnswer is an entry whose head has been read, with its file left open at the body. A body
// read after the entry was replaced or evicted still reads the entry that was opened.
type keptAnswer struct {
	answerHead
	file *os.File
	rest *bufio.Reader
}

func (k *keptAnswer) body() ([]byte, error) {
	defer k.close()
	body, err := io.ReadAll(k.rest)
	if err != nil {
		return nil, err
	}
	if len(body) != k.Size {
		return nil, fmt.Errorf("the kept answer holds %d bytes where its head says %d", len(body), k.Size)
	}
	return body, nil
}

func (k *keptAnswer) close() { _ = k.file.Close() }

// open reads the head of the entry kept under key, and false where none is kept or it cannot be
// read.
func (s answerStore) open(key string) (*keptAnswer, bool) {
	if s.dir == "" {
		return nil, false
	}
	file, err := os.Open(filepath.Join(s.dir, key))
	if err != nil {
		return nil, false
	}
	rest := bufio.NewReader(file)
	line, err := rest.ReadBytes('\n')
	var head answerHead
	if err != nil || json.Unmarshal(line, &head) != nil || head.Tag == "" {
		_ = file.Close()
		return nil, false
	}
	return &keptAnswer{answerHead: head, file: file, rest: rest}, true
}

// keep writes an entry under key, then evicts past the bound. A write that fails leaves the store
// as it was.
func (s answerStore) keep(key string, head answerHead, body []byte) {
	if s.dir == "" || int64(len(body)) > s.bound {
		return
	}
	encoded, err := json.Marshal(head)
	if err != nil || os.MkdirAll(s.dir, 0o700) != nil {
		return
	}
	written, err := os.CreateTemp(s.dir, ".writing-")
	if err != nil {
		return
	}
	_, err = written.Write(append(encoded, '\n'))
	if err == nil {
		_, err = written.Write(body)
	}
	if closeErr := written.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Rename(written.Name(), filepath.Join(s.dir, key))
	}
	if err != nil {
		_ = os.Remove(written.Name())
		return
	}
	if s.countDue() {
		s.evict()
	}
}

// countInterval is how often the store counts what it holds, across every process. A count stats
// each entry, 28 ms at 13,000 entries, so the store may pass its bound by what one interval writes.
const countInterval = time.Minute

// countStamp is the file whose modification time marks the store's last count.
const countStamp = ".counted"

// countDue marks a count as begun and reports true where the last began over countInterval ago.
func (s answerStore) countDue() bool {
	stamp := filepath.Join(s.dir, countStamp)
	if info, err := os.Stat(stamp); err == nil && time.Since(info.ModTime()) < countInterval {
		return false
	}
	now := time.Now()
	err := os.Chtimes(stamp, now, now)
	if errors.Is(err, fs.ErrNotExist) {
		err = os.WriteFile(stamp, nil, 0o600)
	}
	return err == nil
}

// used marks key's entry as read now, so entries read longer ago leave before it.
func (s answerStore) used(key string) {
	now := time.Now()
	_ = os.Chtimes(filepath.Join(s.dir, key), now, now)
}

// evict removes the entries read longest ago until the store holds no more than its bound.
func (s answerStore) evict() {
	entries, err := os.ReadDir(s.dir)
	if err != nil {
		return
	}
	type entry struct {
		name string
		size int64
		used time.Time
	}
	var held []entry
	var total int64
	for _, dirEntry := range entries {
		if dirEntry.Name() == countStamp {
			continue
		}
		info, err := dirEntry.Info()
		if err != nil || !info.Mode().IsRegular() {
			continue
		}
		held = append(held, entry{name: dirEntry.Name(), size: info.Size(), used: info.ModTime()})
		total += info.Size()
	}
	if total <= s.bound {
		return
	}
	slices.SortFunc(held, func(a, b entry) int { return a.used.Compare(b.used) })
	for _, oldest := range held {
		if total <= s.bound {
			return
		}
		if err := os.Remove(filepath.Join(s.dir, oldest.name)); err == nil || errors.Is(err, fs.ErrNotExist) {
			total -= oldest.size
		}
	}
}
