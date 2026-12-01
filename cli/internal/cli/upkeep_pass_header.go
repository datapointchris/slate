package cli

import (
	"net/http"
	"os"
	"strings"
)

// upkeepPassEnv names the upkeep pass an agent's writes run under. A runner
// sets it to the id `slate upkeep run` printed before it starts the agent.
const upkeepPassEnv = "SLATE_UPKEEP_PASS"

// upkeepPassHeader carries the pass on each request. The API stamps every
// write it admits with the pass, and renews the pass's lease.
const upkeepPassHeader = "Slate-Upkeep-Pass"

// carryingUpkeepPass sends the pass SLATE_UPKEEP_PASS names on each request,
// or sends base's requests as they are where it names none.
func carryingUpkeepPass(base http.RoundTripper) http.RoundTripper {
	pass := strings.TrimSpace(os.Getenv(upkeepPassEnv))
	if pass == "" {
		return base
	}
	return stampingUpkeepPass{next: base, pass: pass}
}

type stampingUpkeepPass struct {
	next http.RoundTripper
	pass string
}

func (t stampingUpkeepPass) RoundTrip(req *http.Request) (*http.Response, error) {
	stamped := req.Clone(req.Context())
	stamped.Header.Set(upkeepPassHeader, t.pass)
	return t.next.RoundTrip(stamped)
}
