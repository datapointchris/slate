package cli

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/datapointchris/slate/cli/internal/api"
)

func TestSessionsReport_SendsTheFilesReportWholeToTheSessionsAmounts(t *testing.T) {
	const session = "0f6e2a4c-1b3d-4e5f-8a9b-0c1d2e3f4a5b"
	answer := `{"session":{"id":"` + session + `","first_seen_ts":"2026-11-02T10:00:00Z","message_count":3,"spans":[]},"side_effects":[],"warnings":[]}`
	var sent []string
	var report api.SessionAmountsReport
	stand := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		sent = append(sent, r.Method+" "+r.URL.Path)
		body, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(body, &report)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(answer))
	}))
	defer stand.Close()
	handToken(t, stand.URL, "handed-access-token")
	if _, err := runService(t, "sessions", "report", session, "--file", "testdata/sessions/amounts-report.json"); err != nil {
		t.Fatal(err)
	}
	if len(sent) != 1 || sent[0] != "PUT /api/v1/sessions/"+session+"/amounts" {
		t.Fatalf("sent %v, want the amounts route alone", sent)
	}
	if report.Host == nil || *report.Host != "desk" || len(report.Moments) != 3 || report.Moments[1].Amounts["uncached_input"] != 114483 ||
		report.Moments[2].Subagent == nil || *report.Moments[2].Subagent != "a2932d786d7f73416" {
		t.Fatalf("sent %+v, want the file's host and its three moments as written", report)
	}
}

func TestAmountDigits_GroupsTheWholeAndKeepsTwoPlaces(t *testing.T) {
	for amount, want := range map[float64]string{
		1.5:                "1.5",
		1234567:            "1,234,567",
		0.25:               "0.25",
		0.6000000000000001: "0.6",
		0.4:                "0.4",
	} {
		if got := amountDigits(amount); got != want {
			t.Errorf("amountDigits(%v) = %q, want %q", amount, got, want)
		}
	}
}
