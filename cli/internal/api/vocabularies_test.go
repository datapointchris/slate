package api

import (
	"encoding/json"
	"maps"
	"os"
	"slices"
	"testing"
)

// The CLI refuses a value outside its own copy before the request goes out, so
// a copy the API moved past would refuse what the API takes while both suites
// pass. The API's suite writes the file this reads.
func TestVocabularies_EachCopyHoldsWhatTheAPITakes(t *testing.T) {
	raw, err := os.ReadFile("../../../tests/api/testdata/cli-vocabularies.json")
	if err != nil {
		t.Fatalf("read the API's vocabularies — run tests/api/test_cli_vocabularies.py to write them: %v", err)
	}
	var api map[string]json.RawMessage
	if err := json.Unmarshal(raw, &api); err != nil {
		t.Fatalf("decode the API's vocabularies: %v", err)
	}
	for name, copied := range map[string][]string{
		"claim_states":               ClaimStates,
		"worklog_states":             WorklogStates,
		"idea_states":                IdeaStates,
		"worklog_steps":              WorklogSteps,
		"worklog_link_kinds":         WorklogLinkKinds,
		"issue_statuses":             IssueStatuses,
		"issue_create_statuses":      IssueCreateStatuses,
		"issue_statuses_closed":      IssueStatusesClosed,
		"issue_types":                IssueTypes,
		"dependency_holds":           DependencyHolds,
		"bands":                      Bands,
		"initiative_statuses":        InitiativeStatuses,
		"initiative_sorts":           InitiativeSorts,
		"initiative_statuses_closed": InitiativeStatusesClosed,
		"initiative_optional_steps":  InitiativeOptionalSteps,
		"initiative_reviewed_steps":  InitiativeReviewedSteps,
		"forecast_lanes":             ForecastLanes,
		"forecast_groupings":         ForecastGroupings,
		"pursuit_statuses":           PursuitStatuses,
		"record_kinds":               RecordKinds,
		"document_kinds":             DocumentKinds,
		"queue_steps":                QueueSteps,
		"placed_by":                  PlacedByNames,
		"promote_kinds":              PromoteKinds,
		"promote_initiative_fields":  PromoteFieldsOfKind[PromotedToInitiative],
		"promote_issue_fields":       PromoteFieldsOfKind[PromotedToIssue],
		"promote_shared_fields":      PromoteSharedFields,
		"idea_endings":               IdeaEndings,
	} {
		var theirs []string
		if err := json.Unmarshal(api[name], &theirs); err != nil {
			t.Errorf("decode the API's %s: %v", name, err)
		}
		if !slices.Equal(copied, theirs) {
			t.Errorf("%s = %v, the API's are %v", name, copied, theirs)
		}
	}
	for name, copied := range map[string]map[string]string{"initiative_always_planned_steps": InitiativeAlwaysPlannedSteps} {
		var theirs map[string]string
		if err := json.Unmarshal(api[name], &theirs); err != nil {
			t.Errorf("decode the API's %s: %v", name, err)
		}
		if !maps.Equal(copied, theirs) {
			t.Errorf("%s = %v, the API's are %v", name, copied, theirs)
		}
	}
	for name, copied := range map[string]int{"record_limit_max": RecordLimitMost, "page_rows_max": PageRows} {
		var theirs int
		if err := json.Unmarshal(api[name], &theirs); err != nil {
			t.Errorf("decode the API's %s: %v", name, err)
		}
		if copied != theirs {
			t.Errorf("the CLI copies %s as %d, and the API holds %d", name, copied, theirs)
		}
	}
}
