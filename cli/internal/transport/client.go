// Package transport sends the slate CLI's requests to the slate API and decodes each answer into
// the type its caller names, which is generated from slate's openapi.json. A request sent under
// AskForResource instead keeps its resource answer's body unchanged. It never handles a
// token: the injected *http.Client carries the access token, and the API verifies it against its
// OIDC provider's JWKS.
package transport

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// prefix is where the API serves every resource route on its host; a path
// passed to Get or Send is below it.
const prefix = "/api/v1"

// Client talks to the slate API at baseURL. The http.Client is expected to
// inject the Authorization: Bearer header itself (via an oauth2 token-source
// transport), so this package never handles tokens directly.
type Client struct {
	baseURL string
	http    *http.Client
	wrap    func(error) error
}

// Option sets how a Client behaves beyond its URL and transport.
type Option func(*Client)

// WrapErrors passes every error a request returns through wrap, so the caller
// can attach what it built the client from.
func WrapErrors(wrap func(error) error) Option {
	return func(c *Client) { c.wrap = wrap }
}

// New builds a client for baseURL. Trailing slashes are trimmed because a
// request's URL is baseURL, then prefix, then the path, and prefix starts with
// its own slash: a base ending in one would put a double slash before /api/v1.
func New(baseURL string, httpClient *http.Client, options ...Option) *Client {
	c := &Client{
		baseURL: strings.TrimRight(baseURL, "/"),
		http:    httpClient,
		wrap:    func(err error) error { return err },
	}
	for _, option := range options {
		option(c)
	}
	return c
}

// APIError is a non-2xx response, carrying the HTTP status and the API's decoded
// error message so callers can branch on StatusCode (401 → re-login, 404 → not
// found) and surface the server's message.
type APIError struct {
	StatusCode int
	Status     string
	Message    string
	// Code is the error's `code` where the API named one, such as feed_restored on a 410.
	Code string
}

func (e *APIError) Error() string {
	if e.Message != "" {
		return fmt.Sprintf("API request failed (%s): %s", e.Status, e.Message)
	}
	return fmt.Sprintf("API request failed (%s)", e.Status)
}

// Unauthorized reports whether the error is a 401 — the CLI translates this into
// a "run `slate auth login`" hint rather than a raw API error.
func (e *APIError) Unauthorized() bool { return e.StatusCode == http.StatusUnauthorized }

// Forbidden reports whether the error is a 403.
func (e *APIError) Forbidden() bool { return e.StatusCode == http.StatusForbidden }

// NotFound reports whether the error is a 404.
func (e *APIError) NotFound() bool { return e.StatusCode == http.StatusNotFound }

// Get issues a GET to path (e.g. "/projects") and decodes a 2xx JSON body into
// out. A non-2xx response becomes an *APIError.
func (c *Client) Get(ctx context.Context, path string, out any) error {
	return c.Send(ctx, http.MethodGet, path, nil, out)
}

// GetWithHeader is Get, and also returns the response's header, for a read
// that answers a count beside its body.
func (c *Client) GetWithHeader(ctx context.Context, path string, out any) (http.Header, error) {
	return c.request(ctx, http.MethodGet, path, nil, out)
}

// Send issues an HTTP request to path with an optional JSON body, and decodes a
// 2xx JSON body into out. A nil body sends no payload; a nil out discards the
// response body (for 204 No Content and similar). A non-2xx response becomes an
// *APIError regardless of out.
func (c *Client) Send(ctx context.Context, method, path string, body, out any) error {
	_, err := c.request(ctx, method, path, body, out)
	return err
}

// request is Send, returning the 2xx response's header.
//
// A request that got no response, such as one whose connection was reset, is
// sent once more after a second where its method is idempotent. A POST is not,
// because the server may have acted on it before the connection dropped. Such a
// write fails as an *OutcomeUnknownError instead.
func (c *Client) request(ctx context.Context, method, path string, body, out any) (http.Header, error) {
	header, err := c.exchange(ctx, method, path, body, out)
	var unreached *unreachedError
	if errors.As(err, &unreached) && idempotent[method] {
		select {
		case <-ctx.Done():
		case <-time.After(time.Second):
			header, err = c.exchange(ctx, method, path, body, out)
		}
	}
	if err != nil {
		if !idempotent[method] && mayHaveLanded(err) {
			err = &OutcomeUnknownError{BaseURL: c.baseURL, Method: method, Err: err}
		}
		return nil, c.wrap(err)
	}
	return header, nil
}

// OutcomeUnknownError is a write that reached the slate API and got no whole answer, so
// the API may have carried it out. Sending it again could do it twice.
type OutcomeUnknownError struct {
	BaseURL string
	Method  string
	Err     error
}

func (e *OutcomeUnknownError) Error() string {
	return fmt.Sprintf("the slate API at %s may have carried out the %s before its answer was lost (%v), "+
		"so read the record with `slate show` before sending it again", e.BaseURL, e.Method, e.Err)
}

func (e *OutcomeUnknownError) Unwrap() error { return e.Err }

// mayHaveLanded reports a write failure that came after the request left: a
// connection lost before the whole answer came, or a 502 or 504 from a proxy
// that gave up after forwarding it. A name that never resolved, a dial that
// failed and a person's interrupt each mean the API never acted.
func mayHaveLanded(err error) bool {
	var apiErr *APIError
	if errors.As(err, &apiErr) {
		return apiErr.StatusCode == http.StatusBadGateway || apiErr.StatusCode == http.StatusGatewayTimeout
	}
	var unreached *unreachedError
	return errors.As(err, &unreached) && !NeverSent(err) && !errors.Is(err, context.Canceled)
}

// NeverSent is a name that did not resolve or a connection that did not open,
// so the server never saw the request.
func NeverSent(err error) bool {
	var lookup *net.DNSError
	var op *net.OpError
	return errors.As(err, &lookup) || (errors.As(err, &op) && op.Op == "dial")
}

// FollowRedirectsHeader, sent as "true", asks the API to answer a read of a
// retired number with the record it leads to. Without it the read answers 404
// naming that record, which keeps a client that writes by the id a read
// answered from writing to the wrong record. Every write the CLI sends goes by
// the number typed, so it asks on every request.
const FollowRedirectsHeader = "Slate-Follow-Redirects"

var idempotent = map[string]bool{
	http.MethodGet: true, http.MethodHead: true, http.MethodPut: true, http.MethodDelete: true,
}

// unreachedError is a request that got no HTTP response. within is the http.Client's Timeout
// where that bound ran out, rather than the caller's context.
type unreachedError struct {
	baseURL string
	within  time.Duration
	err     error
}

func (e *unreachedError) Error() string {
	if e.within > 0 {
		return fmt.Sprintf("the slate API at %s gave no answer within %s", e.baseURL, e.within)
	}
	return fmt.Sprintf("reach the slate API at %s: %v", e.baseURL, e.err)
}

func (e *unreachedError) Unwrap() error { return e.err }

// RawBody is a request body sent as its bytes under its own media type, where every other body
// is encoded as JSON. Each send reads it afresh, so a retry sends the whole body again.
type RawBody struct {
	ContentType string
	Bytes       []byte
}

// RawAnswer keeps a 2xx answer's body as its bytes, with the header it came under, where every
// other answer decodes as JSON. Its request accepts any media type, and AnswersRawBytes marks it.
type RawAnswer struct {
	Bytes  []byte
	Header http.Header
}

type rawAnswerKey struct{}

// AnswersRawBytes is whether req reads its answer as a RawAnswer, so a round tripper that keeps
// answers can leave out bytes that may run to megabytes.
func AnswersRawBytes(req *http.Request) bool {
	raw, _ := req.Context().Value(rawAnswerKey{}).(bool)
	return raw
}

func (c *Client) exchange(ctx context.Context, method, path string, body, out any) (http.Header, error) {
	var reader io.Reader
	contentType := "application/json"
	switch sent := body.(type) {
	case nil:
	case RawBody:
		reader, contentType = bytes.NewReader(sent.Bytes), sent.ContentType
	default:
		encoded, err := json.Marshal(body)
		if err != nil {
			return nil, fmt.Errorf("encode request body: %w", err)
		}
		reader = bytes.NewReader(encoded)
	}
	raw, answersRaw := out.(*RawAnswer)
	requestCtx := ctx
	if answersRaw {
		requestCtx = context.WithValue(ctx, rawAnswerKey{}, true)
	}

	req, err := http.NewRequestWithContext(requestCtx, method, c.baseURL+prefix+selectingFields(ctx, method, path), reader)
	if err != nil {
		return nil, err
	}
	answer, askedForResource := ctx.Value(resourceAnswerKey{}).(*ResourceAnswer)
	cutAnswer := cutsAnswer(ctx, method)
	switch {
	case answersRaw:
		req.Header.Set("Accept", "*/*")
	case askedForResource:
		req.Header.Set("Accept", namingSpec(answer.mediaType))
	case cutAnswer:
		req.Header.Set("Accept", cutAccept)
	default:
		req.Header.Set("Accept", namingSpec("application/json"))
	}
	req.Header.Set(FollowRedirectsHeader, "true")
	if body != nil {
		req.Header.Set("Content-Type", contentType)
	}

	resp, err := c.http.Do(req)
	if err != nil {
		unreached := &unreachedError{baseURL: c.baseURL, err: err}
		var transport *url.Error
		if errors.As(err, &transport) && transport.Timeout() && ctx.Err() == nil {
			unreached.within = c.http.Timeout
		}
		return nil, unreached
	}
	defer func() { _ = resp.Body.Close() }()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		refusal := decodeAPIError(resp)
		if cutAnswer && refusesAListedKey(refusal) {
			_ = resp.Body.Close()
			return c.exchange(answeringWhole(ctx), method, path, body, out)
		}
		return nil, refusal
	}
	// A whole answer to a PATCH still holds every field selected, and the write has taken effect, so
	// only a read is refused for lacking the header.
	if method == http.MethodGet && selectsFields(ctx, method) && !cutAnswer && resp.Header.Get(FieldsHeader) == "" {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil, &FieldsIgnoredError{BaseURL: c.baseURL}
	}
	if kept, ok := ctx.Value(answeredHeaderKey{}).(*AnsweredHeader); ok && kept.Header == nil {
		kept.Header = resp.Header.Clone()
	}
	if askedForResource {
		return resp.Header, answer.keep(c.baseURL, req.Method, resp)
	}
	if answersRaw {
		read, err := io.ReadAll(resp.Body)
		if err != nil {
			return nil, &unreachedError{baseURL: c.baseURL, err: fmt.Errorf("read the answer's body: %w", err)}
		}
		raw.Bytes, raw.Header = read, resp.Header.Clone()
		return resp.Header, nil
	}
	if out == nil {
		_, _ = io.Copy(io.Discard, resp.Body)
		return resp.Header, nil
	}
	if err := json.NewDecoder(resp.Body).Decode(out); err != nil {
		return nil, fmt.Errorf("decode API response: %w", err)
	}
	return resp.Header, nil
}

// ResourceMediaType is the media type under which slate's API answers a record
// as a fleet resource. A route that serves no resource answers plain JSON to it.
const ResourceMediaType = "application/vnd.fleet.resource+json"

// AnswerSpec names the shape of each answer this CLI reads, as the `spec` parameter on the
// resource type and on plain JSON. The API logs it as `client_spec`, so its readers can tell when
// no client still reads a shape it means to drop.
const AnswerSpec = "2"

// namingSpec is mediaType with AnswerSpec named, where the API reads it. The answer's content type
// stays bare, so ResourceAnswer compares it with mediaType alone.
func namingSpec(mediaType string) string {
	if mediaType != ResourceMediaType && mediaType != "application/json" {
		return mediaType
	}
	return mediaType + "; spec=" + AnswerSpec
}

// FirstReleaseServingResources is the API release that first answers ResourceMediaType.
const FirstReleaseServingResources = "v0.79.0"

// CloudEventsBatchMediaType is the media type under which the change feed answers its rows as a
// JSON array of CloudEvents, the batched content mode of CloudEvents' JSON format.
const CloudEventsBatchMediaType = "application/cloudevents-batch+json"

// ResourceAnswer holds the body that a request sent under AskForResource or AskForMediaType
// answered, unchanged.
type ResourceAnswer struct {
	Body      json.RawMessage
	mediaType string
}

type resourceAnswerKey struct{}

// AskForResource returns a context under which a request asks for ResourceMediaType and keeps the
// answer's body in the ResourceAnswer, decoding nothing into the request's own result. The Accept
// header rides the context as gRPC's outgoing metadata does, so every request method in api
// serves both shapes.
func AskForResource(ctx context.Context) (context.Context, *ResourceAnswer) {
	return AskForMediaType(ctx, ResourceMediaType)
}

// AskForMediaType is AskForResource for any media type a route serves beside plain JSON, such as
// CloudEventsBatchMediaType.
func AskForMediaType(ctx context.Context, mediaType string) (context.Context, *ResourceAnswer) {
	answer := &ResourceAnswer{mediaType: mediaType}
	return context.WithValue(ctx, resourceAnswerKey{}, answer), answer
}

type selectedFieldsKey struct{}

// SelectFields returns a context under which each GET and each PATCH asks the API for only the
// fields named, as the `fields` query parameter takes them: paths, field groups and sets,
// comma-separated. A PATCH on a record answers the record it wrote, so the API composes only what
// those fields read. It rides the context as AskForResource does, so every read and edit method in
// api sends it.
func SelectFields(ctx context.Context, fields string) context.Context {
	return context.WithValue(ctx, selectedFieldsKey{}, fields)
}

// SelectedFieldsMediaType is the media type under which a route that serves no resource answers
// its default answer cut to the fields selected.
const SelectedFieldsMediaType = "application/vnd.slate.selected-fields+json"

type cutAnswerKey struct{}

// CutAnswer returns a context under which each GET asks a route that serves no resource for only
// the fields named, under SelectedFieldsMediaType, and decodes the cut answer into the request's
// own result. A key the cut leaves out decodes as its zero value. An API older than `fields`
// answers whole, and the whole answer decodes into the same result. An API that lacks a listed
// key refuses the cut, and the read is sent again whole. So neither a rollback nor a CLI a key
// ahead of its API fails the read.
func CutAnswer(ctx context.Context, fields string) context.Context {
	return context.WithValue(SelectFields(ctx, fields), cutAnswerKey{}, true)
}

// cutAccept asks for the cut answer and names AnswerSpec on plain JSON, which weighs less. The API
// reads `spec` from plain JSON alone, and an API older than `fields` answers that type.
var cutAccept = SelectedFieldsMediaType + ", " + namingSpec("application/json") + "; q=0.9"

// cutsAnswer reports whether ctx cuts the default answer of a request sent with method, which only
// a GET does.
func cutsAnswer(ctx context.Context, method string) bool {
	cut, _ := ctx.Value(cutAnswerKey{}).(bool)
	return cut && method == http.MethodGet && selectsFields(ctx, method)
}

// answeringWhole is ctx with its cut and its fields taken off.
func answeringWhole(ctx context.Context) context.Context {
	return context.WithValue(SelectFields(ctx, ""), cutAnswerKey{}, false)
}

// refusesAListedKey reports whether err is the API's refusal of a `fields` path that its answer
// lacks.
func refusesAListedKey(err error) bool {
	var refusal *APIError
	return errors.As(err, &refusal) && refusal.StatusCode == http.StatusUnprocessableEntity && refusal.Code == "unknown_field"
}

// FieldsHeader names the paths that a cut answer holds. An API older than `fields` answers whole
// and sends none.
const FieldsHeader = "Slate-Fields"

// FieldsIgnoredError is a 2xx answer to a read that selected fields, which came back with no
// FieldsHeader, so the API answered it whole.
type FieldsIgnoredError struct {
	BaseURL string
}

func (e *FieldsIgnoredError) Error() string {
	return fmt.Sprintf("the slate API at %s answered whole, without %s, so it is older than the release that cuts a read to --fields",
		e.BaseURL, FieldsHeader)
}

// selectsFields reports whether ctx selects fields for a request sent with method.
func selectsFields(ctx context.Context, method string) bool {
	fields, _ := ctx.Value(selectedFieldsKey{}).(string)
	return fields != "" && (method == http.MethodGet || method == http.MethodPatch)
}

// selectingFields is path with the fields that ctx selects added to its query, on a GET or a PATCH
// alone.
func selectingFields(ctx context.Context, method, path string) string {
	if !selectsFields(ctx, method) {
		return path
	}
	fields, _ := ctx.Value(selectedFieldsKey{}).(string)
	separator := "?"
	if strings.Contains(path, "?") {
		separator = "&"
	}
	return path + separator + "fields=" + url.QueryEscape(fields)
}

// AnswerAskedFor is the answer that ctx asks a request to keep, and false where it asks for none.
func AnswerAskedFor(ctx context.Context) (*ResourceAnswer, bool) {
	answer, asked := ctx.Value(resourceAnswerKey{}).(*ResourceAnswer)
	return answer, asked
}

// AnsweredHeader holds the header of the first 2xx answer to a request sent under the context
// that KeepAnsweredHeader returned.
type AnsweredHeader struct {
	http.Header
}

type answeredHeaderKey struct{}

// KeepAnsweredHeader returns a context under which the first request answered 2xx keeps its
// header, such as the Slate-Feed-Cursor of the read that a follow starts from. A later request
// under the same context leaves it alone, so the reads a show makes after its first one cannot
// move a follow's start past what the first one printed.
func KeepAnsweredHeader(ctx context.Context) (context.Context, *AnsweredHeader) {
	kept := &AnsweredHeader{}
	return context.WithValue(ctx, answeredHeaderKey{}, kept), kept
}

// NoResourceError is a 2xx answer in a media type other than ResourceMediaType, from an API
// released before FirstReleaseServingResources, such as one rolled back. Such an API carries out a
// write before it answers, so Wrote marks a request other than a read, and Record is the record
// number that its plain answer names, or 0.
type NoResourceError struct {
	BaseURL     string
	ContentType string
	Wrote       bool
	Record      int
	// Asked is the media type the request asked for, where it was other than ResourceMediaType.
	Asked string
}

func (e *NoResourceError) Error() string {
	if e.Asked != "" && e.Asked != ResourceMediaType {
		return fmt.Sprintf("the slate API at %s answered %s rather than %s, so it is older than the release that serves it",
			e.BaseURL, e.ContentType, e.Asked)
	}
	older := fmt.Sprintf("the slate API at %s answered %s rather than %s, so it is older than %s, the release that serves records as resources",
		e.BaseURL, e.ContentType, ResourceMediaType, FirstReleaseServingResources)
	switch {
	case !e.Wrote:
		return older + ", and this CLI's --json prints only the resource"
	case e.Record > 0:
		return fmt.Sprintf("%s. The write took effect on #%d, so read it with `slate show %d` rather than sending it again", older, e.Record, e.Record)
	default:
		return older + ". The write took effect, so read the record with `slate show` rather than sending it again"
	}
}

func (a *ResourceAnswer) keep(baseURL, method string, resp *http.Response) error {
	contentType, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if contentType != a.mediaType {
		refused := &NoResourceError{BaseURL: baseURL, ContentType: cmp.Or(contentType, "no content type"), Asked: a.mediaType}
		if method != http.MethodGet && method != http.MethodHead {
			refused.Wrote = true
			plain, _ := io.ReadAll(io.LimitReader(resp.Body, plainAnswerLimit))
			refused.Record = recordNamed(plain)
		}
		_, _ = io.Copy(io.Discard, resp.Body)
		return refused
	}
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return fmt.Errorf("read API response: %w", err)
	}
	a.Body = body
	return nil
}

// plainAnswerLimit bounds how much of an older API's plain write answer recordNamed reads.
const plainAnswerLimit = 1 << 20

// recordNamed is the number of the record that an older API's plain write answer holds under its
// kind's key, as {"issue": {"number": 501, ...}, "side_effects": [...]}, or 0 where it holds none.
func recordNamed(plain []byte) int {
	var answer map[string]json.RawMessage
	if json.Unmarshal(plain, &answer) != nil {
		return 0
	}
	for key, value := range answer {
		if key == "side_effects" || key == "warnings" {
			continue
		}
		var record struct {
			Number int `json:"number"`
		}
		if json.Unmarshal(value, &record) == nil && record.Number > 0 {
			return record.Number
		}
	}
	return 0
}

// decodeAPIError builds an *APIError from a non-2xx response, best-effort
// decoding the error envelope. The API writes errors as
// {"error": "<status phrase>", "message": "<reason>"}, and the reason is always
// a string; a body that is not that shape (a proxy error page, a login
// redirect) still yields a usable status-only error.
func decodeAPIError(resp *http.Response) error {
	apiErr := &APIError{StatusCode: resp.StatusCode, Status: resp.Status}
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 16<<10))

	var envelope struct {
		Error   string `json:"error"`
		Message string `json:"message"`
		Code    string `json:"code"`
	}
	if json.Unmarshal(body, &envelope) == nil {
		apiErr.Code = envelope.Code
		switch {
		case envelope.Message != "":
			apiErr.Message = envelope.Message
		case envelope.Error != "":
			apiErr.Message = envelope.Error
		}
	}
	return apiErr
}

// MergeClearNulls marshals a typed partial-update body to a JSON object and adds
// an explicit null for each field named in clear (API JSON keys). Sending an
// explicit null is the only way to clear a field, because the typed struct's
// omitempty drops it from the payload entirely and the API reads an absent
// field as "leave it alone".
func MergeClearNulls(input any, clear []string) (map[string]json.RawMessage, error) {
	raw, err := json.Marshal(input)
	if err != nil {
		return nil, err
	}
	body := map[string]json.RawMessage{}
	if err := json.Unmarshal(raw, &body); err != nil {
		return nil, err
	}
	for _, field := range clear {
		body[field] = json.RawMessage("null")
	}
	return body, nil
}
