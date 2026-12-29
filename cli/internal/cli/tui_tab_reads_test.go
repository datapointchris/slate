package cli

import (
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"

	"go.opentelemetry.io/otel/baggage"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// Each tab's reads name the tab as their caller, so slate's spans count each tab's load. A frame
// asks each route that a tab cuts for its field list, under the cut's media type. --json asks for
// every key, because each tab's snapshot prints its reads whole.
func TestEachTabNamesItselfAsItsReadsCallerAndCutsOnlyWhatItsFrameLeavesUndrawn(t *testing.T) {
	cuts := map[string]drawnFields{
		"/api/v1/initiatives/board": initiativeBoardFields,
		"/api/v1/queue/board":       queueBoardFields,
		"/api/v1/repos/board":       repoBoardFields,
		"/api/v1/forecasts":         forecastFields,
		"/api/v1/documents":         documentListFields,
	}
	type sent struct{ path, caller, fields, accept string }
	var (
		mu   sync.Mutex
		seen []sent
	)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		bag, _ := baggage.Parse(r.Header.Get("baggage"))
		mu.Lock()
		seen = append(seen, sent{r.URL.Path, bag.Member(callerBaggageKey).Value(), r.URL.Query().Get("fields"), r.Header.Get("Accept")})
		mu.Unlock()
		http.NotFound(w, r)
	}))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-token")

	cutSeen := map[string]bool{}
	for _, tab := range tuiTabNames() {
		for _, mode := range []string{"--once", "--json"} {
			seen = nil
			_ = runLine(t, "tui", "--view", tab, mode)
			if len(seen) == 0 {
				t.Errorf("slate tui --view %s %s sent no read", tab, mode)
			}
			for _, read := range seen {
				if read.caller != tabCaller(tab) {
					t.Errorf("slate tui --view %s %s read %s as %q, want %q", tab, mode, read.path, read.caller, tabCaller(tab))
				}
				want, cut := cuts[read.path]
				switch {
				case mode == "--json" || !cut:
					if read.fields != "" {
						t.Errorf("slate tui --view %s %s asked %s for fields %q, want every key", tab, mode, read.path, read.fields)
					}
				case read.fields != string(want) || read.accept != transport.SelectedFieldsMediaType:
					t.Errorf("slate tui --view %s %s asked %s for fields %q under %q, want its field list under %q",
						tab, mode, read.path, read.fields, read.accept, transport.SelectedFieldsMediaType)
				default:
					cutSeen[read.path] = true
				}
			}
		}
	}
	for path := range cuts {
		if !cutSeen[path] {
			t.Errorf("no tab's frame read %s cut to its field list", path)
		}
	}
}
