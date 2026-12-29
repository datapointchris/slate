package cli

import (
	"context"
	"net/http"
	"sync"

	"go.opentelemetry.io/otel/baggage"
)

// callerBaggageKey is the baggage member naming the program that ran slate. A spawner sets it only
// in the BAGGAGE of the slate it runs, as fleet.caller.name=<program>, because every descendant
// inherits BAGGAGE. The API copies every member onto its spans, so slate's load reads per caller.
const callerBaggageKey = "fleet.caller.name"

// namingCaller sends each request as slate/<version>, with its caller in the baggage: the one the
// request's context names, else the parent process's name.
func namingCaller(base http.RoundTripper) http.RoundTripper {
	return callerNaming{next: base, parent: sync.OnceValue(parentCaller)}
}

type callerNaming struct {
	next   http.RoundTripper
	parent func() string
}

func (t callerNaming) RoundTrip(req *http.Request) (*http.Response, error) {
	ctx := req.Context()
	if baggage.FromContext(ctx).Member(callerBaggageKey).Key() == "" {
		ctx = withCallerName(ctx, t.parent())
	}
	named := req.Clone(ctx)
	named.Header.Set("User-Agent", "slate/"+version)
	return t.next.RoundTrip(named)
}

// withCallerName is ctx naming caller as the program its requests are sent for, over any caller
// it inherited. Code inside this binary may send requests under it to name a part of itself as
// the caller. An empty caller leaves ctx as it is.
func withCallerName(ctx context.Context, caller string) context.Context {
	if caller == "" {
		return ctx
	}
	member, err := baggage.NewMemberRaw(callerBaggageKey, caller)
	if err != nil {
		return ctx
	}
	bag, err := baggage.FromContext(ctx).SetMember(member)
	if err != nil {
		return ctx
	}
	return baggage.ContextWithBaggage(ctx, bag)
}

// parentCaller names the caller after the process that started slate, as parent:<name>, so a
// reader tells it from a name a spawner chose. It is "" where the name cannot be read.
func parentCaller() string {
	name := parentProcessName()
	if name == "" {
		return ""
	}
	return "parent:" + name
}
