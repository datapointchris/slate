package cli

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"gopkg.in/yaml.v3"
)

func TestWeights_ShowAndEachFileMatchTheirSchemas(t *testing.T) {
	recorded, err := os.ReadFile(filepath.Join("testdata", "weights", "show.json"))
	if err != nil {
		t.Fatal(err)
	}
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write(recorded)
	}))
	t.Cleanup(api.Close)
	handToken(t, api.URL, "handed-access-token")
	out, err := runService(t, "weights", "show", "--json")
	if err != nil {
		t.Fatal(err)
	}
	validateAgainst(t, "weights-show.schema.json", out)
	printed, err := runService(t, "weights", "show")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(printed, "hours            0       1.5") {
		t.Errorf("weights show lists no undeclared hours at weight 0:\n%s", printed)
	}

	for _, name := range []string{"slate-weights.yaml", "hours.yaml"} {
		text, err := os.ReadFile(filepath.Join("testdata", "weights", name))
		if err != nil {
			t.Fatal(err)
		}
		var file map[string]any
		if err := yaml.Unmarshal(text, &file); err != nil {
			t.Fatal(err)
		}
		document, err := json.Marshal(file)
		if err != nil {
			t.Fatal(err)
		}
		validateAgainst(t, "weights.schema.json", string(document))
	}
}
