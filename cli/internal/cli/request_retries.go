package cli

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"net/http"
	"strconv"
	"syscall"
	"time"

	"github.com/datapointchris/slate/cli/internal/transport"
)

const (
	requestAttempts = 3
	longestPause    = 20 * time.Second
)

// retryingTransport tries a request again where the API gave no answer. A read
// retries a failure to reach it, a lost or cut-short answer, and a 429, 502, 503 or 504.
// A write retries only a failure before it was sent, because a retry after that
// could do it twice. Every answer is read whole here, so one cut short is a failure
// of the request rather than a decode error.
type retryingTransport struct {
	next  http.RoundTripper
	pause func(attempt int, resp *http.Response) time.Duration
}

func (t retryingTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	for attempt := 1; ; attempt++ {
		resp, err := t.next.RoundTrip(req)
		if err == nil {
			if err = readWhole(resp); err != nil {
				resp = nil
			}
		}
		if attempt == requestAttempts || !worthRetrying(req.Method, resp, err) {
			return resp, err
		}
		pause := t.pause(attempt, resp)
		if resp != nil {
			_, _ = io.Copy(io.Discard, resp.Body)
			_ = resp.Body.Close()
		}
		select {
		case <-time.After(pause):
		case <-req.Context().Done():
			return nil, req.Context().Err()
		}
		req = req.Clone(req.Context())
		if req.GetBody != nil {
			body, bodyErr := req.GetBody()
			if bodyErr != nil {
				return nil, bodyErr
			}
			req.Body = body
		}
	}
}

// answerCutShort is a body that broke after its status arrived.
type answerCutShort struct{ error }

func (c answerCutShort) Unwrap() error { return c.error }

func readWhole(resp *http.Response) error {
	defer func() { _ = resp.Body.Close() }()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return answerCutShort{fmt.Errorf("read the answer: %w", err)}
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	return nil
}

func worthRetrying(method string, resp *http.Response, err error) bool {
	read := method == http.MethodGet
	if err != nil {
		return transport.NeverSent(err) || (read && lostInTransport(err))
	}
	if !read {
		return false
	}
	switch resp.StatusCode {
	case http.StatusTooManyRequests, http.StatusBadGateway, http.StatusServiceUnavailable, http.StatusGatewayTimeout:
		return true
	}
	return false
}

// lostInTransport is a request the server may have seen and never answered: a
// reset, a broken pipe, a timeout or an answer cut short. Any other transport
// failure, such as a certificate this box does not trust, fails the same way on
// every attempt, so it is the answer. A *url.Error reports a timeout only where
// the failure it wraps is one.
func lostInTransport(err error) bool {
	var timeout interface{ Timeout() bool }
	var cut answerCutShort
	return errors.Is(err, syscall.ECONNRESET) || errors.Is(err, syscall.EPIPE) ||
		errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) ||
		errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &timeout) && timeout.Timeout()) ||
		errors.As(err, &cut)
}

// randomPause waits what the server's Retry-After says, or else a random fraction
// of 2^(attempt-1) seconds, as the AWS CLI's standard mode does.
func randomPause(attempt int, resp *http.Response) time.Duration {
	if resp != nil {
		if seconds, err := strconv.Atoi(resp.Header.Get("Retry-After")); err == nil && seconds >= 0 {
			return min(time.Duration(seconds)*time.Second, longestPause)
		}
	}
	window := time.Second << (attempt - 1)
	return min(time.Duration(rand.Int64N(int64(window))), longestPause)
}
