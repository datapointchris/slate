package cli

import (
	"net/http/httptest"
	"strings"
	"testing"
)

// The verb prints the route's answer whole under --json, and each pair with its paths without it.
func TestInitiativesSharedPaths_PrintsTheCutAndEachPair(t *testing.T) {
	server := httptest.NewServer(servePlanViews(t))
	t.Cleanup(server.Close)
	asService(t, serviceIDP(t).URL, server.URL, serviceSecret)

	out, err := runService(t, "initiatives", "shared-paths", "--pursuit", "Interaction", "--json")
	if err != nil {
		t.Fatal(err)
	}
	validateAgainst(t, "initiative-shared-paths.schema.json", out)

	text, err := runService(t, "initiatives", "shared-paths")
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"3 plans, 2 pairs sharing paths", "#101 and #102 share 3 paths:", "    tracker:cmd/vocab.go"} {
		if !strings.Contains(text, want) {
			t.Errorf("shared-paths should print %q:\n%s", want, text)
		}
	}
}
