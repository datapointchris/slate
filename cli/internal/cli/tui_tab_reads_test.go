package cli

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"go.opentelemetry.io/otel/baggage"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// Each tab's reads name the tab as their caller, so slate's spans count each tab's load. --json
// asks for every key, because each tab's snapshot prints its reads whole.
func TestEachTabNamesItselfAsItsReadsCallerAndItsSnapshotReadsWhole(t *testing.T) {
	type sent struct{ path, caller, fields string }
	var (
		mu   sync.Mutex
		seen []sent
	)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		bag, _ := baggage.Parse(r.Header.Get("baggage"))
		mu.Lock()
		seen = append(seen, sent{r.URL.Path, bag.Member(callerBaggageKey).Value(), r.URL.Query().Get("fields")})
		mu.Unlock()
		http.NotFound(w, r)
	}))
	t.Cleanup(server.Close)
	handToken(t, server.URL, "handed-token")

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
				if mode == "--json" && read.fields != "" {
					t.Errorf("slate tui --view %s --json asked %s for fields %q, want every key", tab, read.path, read.fields)
				}
			}
		}
	}
}

// cuttingByFields serves what serve answers, cut as slate's API cuts it where the request asks for
// the cut: a path keeps its key and every key inside it, and each item of a list is cut alike. A
// tab's stand-in serves through it, so a tab test draws what production sends that tab. A key that
// a frame draws while its tab's list leaves it out then draws blank in the test.
func cuttingByFields(serve http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		fields := r.URL.Query().Get("fields")
		if fields == "" || !strings.HasPrefix(r.Header.Get("Accept"), transport.SelectedFieldsMediaType) {
			serve(w, r)
			return
		}
		answered := httptest.NewRecorder()
		serve(answered, r)
		var answer any
		decoder := json.NewDecoder(bytes.NewReader(answered.Body.Bytes()))
		decoder.UseNumber()
		if answered.Code/100 != 2 || decoder.Decode(&answer) != nil {
			for key, values := range answered.Header() {
				w.Header()[key] = values
			}
			w.WriteHeader(answered.Code)
			_, _ = w.Write(answered.Body.Bytes())
			return
		}
		kept := keyTree{}
		for _, path := range strings.Split(fields, ",") {
			kept.add(path)
		}
		body, err := json.Marshal(kept.cut(answer))
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		for key, values := range answered.Header() {
			w.Header()[key] = values
		}
		w.Header().Set("Content-Type", transport.SelectedFieldsMediaType)
		w.Header().Set(transport.FieldsHeader, fields)
		w.WriteHeader(answered.Code)
		_, _ = w.Write(body)
	}
}

// keyTree is the keys a cut keeps, each holding the keys it keeps inside it, or nil for all of them.
type keyTree map[string]keyTree

func (t keyTree) add(path string) {
	head, rest, nested := strings.Cut(path, ".")
	inside, seen := t[head]
	switch {
	case !nested:
		t[head] = nil
	case seen && inside == nil:
	default:
		if inside == nil {
			inside = keyTree{}
			t[head] = inside
		}
		inside.add(rest)
	}
}

func (t keyTree) cut(value any) any {
	switch value := value.(type) {
	case []any:
		for i, item := range value {
			value[i] = t.cut(item)
		}
		return value
	case map[string]any:
		kept := map[string]any{}
		for key, inside := range t {
			held, ok := value[key]
			switch {
			case !ok:
			case inside == nil:
				kept[key] = held
			default:
				kept[key] = inside.cut(held)
			}
		}
		return kept
	}
	return value
}
