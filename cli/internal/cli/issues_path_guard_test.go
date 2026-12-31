package cli

import (
	"testing"

	"github.com/datapointchris/slate/cli/internal/api"
)

// The API answers --path ./audit/rows.go as it answers audit/rows.go, so the guard takes that
// answer rather than reading it as one from an API older than the filter.
func TestIssuesListTakesAnAnswerToAPathSpelledWithDotSegments(t *testing.T) {
	repo := "fleet"
	met := []api.Issue{{Number: 1, Footprint: []api.FootprintMember{{Repo: repo, Paths: []string{"audit"}}}}}
	if err := honoredPaths(&repo, []string{"./audit//rows.go"}, met); err != nil {
		t.Errorf("the guard refused an issue whose footprint meets the asked path: %v", err)
	}
	unmet := []api.Issue{{Number: 2, Footprint: []api.FootprintMember{{Repo: repo, Paths: []string{"docs"}}}}}
	if err := honoredPaths(&repo, []string{"./audit/rows.go"}, unmet); err == nil {
		t.Error("the guard took an issue whose footprint meets no asked path")
	}
}
