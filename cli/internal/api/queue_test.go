package api

import (
	"encoding/json"
	"testing"
)

// `slate next` and the rounds tab read each row's record as the read its kind names.
func TestQueueRow_DecodesTheRecordItsKindNames(t *testing.T) {
	sent := `{"queue":[{"kind":"issue","number":412,"title":"t","step":"build","holder":null,"overlaps":[],` +
		`"record":{"number":412,"title":"t","footprint":[{"repo":"slate","paths":["src/api"]}]}}],` +
		`"claimed":[{"kind":"idea","number":7,"title":"i","step":"discuss","holder":"agent-a","overlaps":[],` +
		`"record":{"number":7,"title":"i"}}]}`
	var queue Queue
	if err := json.Unmarshal([]byte(sent), &queue); err != nil {
		t.Fatalf("decode: %v", err)
	}
	if issue := queue.Queue[0].Issue; issue == nil || issue.Footprint[0].Paths[0] != "src/api" {
		t.Fatalf("queue[0].Issue = %+v, want the issue with its paths", issue)
	}
	if idea := queue.Claimed[0].Idea; idea == nil || idea.Number != 7 {
		t.Fatalf("claimed[0].Idea = %+v, want idea #7", idea)
	}
}
