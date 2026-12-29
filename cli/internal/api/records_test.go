package api

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestMostRecordsInABatchIsTheAPIsBound(t *testing.T) {
	spec, err := os.ReadFile(filepath.Join("..", "..", "..", "openapi.json"))
	if err != nil {
		t.Fatal(err)
	}
	var document struct {
		Paths map[string]map[string]struct {
			Parameters []struct {
				Name   string `json:"name"`
				Schema struct {
					MaxItems int `json:"maxItems"`
				} `json:"schema"`
			} `json:"parameters"`
		} `json:"paths"`
	}
	if err := json.Unmarshal(spec, &document); err != nil {
		t.Fatal(err)
	}
	published := 0
	for _, parameter := range document.Paths["/api/v1/records/batch"]["get"].Parameters {
		if parameter.Name == "number" {
			published = parameter.Schema.MaxItems
		}
	}
	if published != MostRecordsInABatch {
		t.Fatalf("openapi.json bounds the batch read's number at %d, and MostRecordsInABatch is %d", published, MostRecordsInABatch)
	}
}
