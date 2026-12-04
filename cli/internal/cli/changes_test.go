package cli

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestChangesExportRequestMaxIsTheAPIsCap(t *testing.T) {
	spec, err := os.ReadFile(filepath.Join("..", "..", "..", "openapi.json"))
	if err != nil {
		t.Fatal(err)
	}
	var document struct {
		Components struct {
			Schemas map[string]struct {
				Properties map[string]struct {
					MaxItems int `json:"maxItems"`
				} `json:"properties"`
			} `json:"schemas"`
		} `json:"components"`
	}
	if err := json.Unmarshal(spec, &document); err != nil {
		t.Fatal(err)
	}
	if published := document.Components.Schemas["ChangesExport"].Properties["ids"].MaxItems; published != changesExportRequestMax {
		t.Fatalf("openapi.json caps ChangesExport.ids at %d, and changesExportRequestMax is %d", published, changesExportRequestMax)
	}
}
