// Package slatefake serves slate's API in a test from the answers the test supplies, through the
// strict server interface generated from slate's openapi.json.
//
// A test implements the routes it reaches, and embeds slateclient.StrictServerInterface for the
// rest:
//
//	type answers struct{ slateclient.StrictServerInterface }
//
//	func (answers) IssuesReadOne(_ context.Context, r slateclient.IssuesReadOneRequestObject) (slateclient.IssuesReadOneResponseObject, error) {
//		return slateclient.IssuesReadOne200JSONResponse{Number: 42, Title: "a title"}, nil
//	}
//
//	server := slatefake.Serve(t, answers{})
//
// A route that the test left unimplemented answers 501 and names its operation. The strict request
// objects carry no headers, so an answer that depends on one, such as the media type that Accept
// names, reads it with RequestHeader.
package slatefake

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	slateclient "github.com/datapointchris/slate/client"
)

// Serve starts a server answering every route of slate's API through answers, and closes it when
// the test ends. A client takes its URL as a deployment's API URL.
func Serve(t testing.TB, answers slateclient.StrictServerInterface) *httptest.Server {
	t.Helper()
	strict := slateclient.NewStrictHandlerWithOptions(answers, []slateclient.StrictMiddlewareFunc{answerUnimplemented, keepRequestHeader}, slateclient.StrictHTTPServerOptions{
		RequestErrorHandlerFunc: func(w http.ResponseWriter, _ *http.Request, err error) {
			writeError(w, http.StatusUnprocessableEntity, err.Error())
		},
		ResponseErrorHandlerFunc: func(w http.ResponseWriter, _ *http.Request, err error) {
			status := http.StatusInternalServerError
			if _, ok := err.(unimplemented); ok {
				status = http.StatusNotImplemented
			}
			writeError(w, status, err.Error())
		},
	})
	server := httptest.NewServer(slateclient.Handler(strict))
	t.Cleanup(server.Close)
	return server
}

// unimplemented is a route whose method panicked, as the nil embedded interface does for a
// method that the test left out.
type unimplemented struct {
	operation string
	recovered any
}

func (u unimplemented) Error() string {
	return fmt.Sprintf("slatefake: %s has no answer in this test: %v", u.operation, u.recovered)
}

func answerUnimplemented(next slateclient.StrictHandlerFunc, operation string) slateclient.StrictHandlerFunc {
	return func(ctx context.Context, w http.ResponseWriter, r *http.Request, request any) (response any, err error) {
		defer func() {
			if recovered := recover(); recovered != nil {
				response, err = nil, unimplemented{operation: operation, recovered: recovered}
			}
		}()
		return next(ctx, w, r, request)
	}
}

type requestHeaderKey struct{}

// RequestHeader is the header of the request that an answer is serving.
func RequestHeader(ctx context.Context) http.Header {
	header, _ := ctx.Value(requestHeaderKey{}).(http.Header)
	return header
}

func keepRequestHeader(next slateclient.StrictHandlerFunc, _ string) slateclient.StrictHandlerFunc {
	return func(ctx context.Context, w http.ResponseWriter, r *http.Request, request any) (any, error) {
		return next(context.WithValue(ctx, requestHeaderKey{}, r.Header), w, r, request)
	}
}

// writeError answers as slate's API does, with the status phrase and the reason.
func writeError(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]string{"error": http.StatusText(status), "message": message})
}
