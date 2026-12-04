// Package api is the slate CLI's requests to the slate API: one method for each route the CLI
// sends. transport sends each request, and its answer decodes into the type that oapi-codegen
// generates from slate's openapi.json.
package api

import (
	"net/http"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// Client sends the CLI's requests through a transport.Client.
type Client struct{ *transport.Client }

// New builds a client for baseURL, as transport.New does.
func New(baseURL string, httpClient *http.Client, options ...transport.Option) *Client {
	return &Client{transport.New(baseURL, httpClient, options...)}
}
