package cli

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/datapointchris/slate/cli/internal/api"
)

func TestSessionsReport_SendsAmountsAndAnAPIBeforeAmountsTakesTokens(t *testing.T) {
	const session = "0f6e2a4c-1b3d-4e5f-8a9b-0c1d2e3f4a5b"
	answer := `{"session":{"id":"` + session + `","first_seen_ts":"2026-11-02T10:00:00Z","message_count":5,"spans":[]},"side_effects":[],"warnings":[]}`
	for _, beforeAmounts := range []bool{false, true} {
		var sent []string
		var moments api.SessionAmountsReport
		var messages api.SessionUsageReport
		stand := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			sent = append(sent, r.URL.Path)
			body, _ := io.ReadAll(r.Body)
			w.Header().Set("Content-Type", "application/json")
			switch {
			case strings.HasSuffix(r.URL.Path, "/amounts") && beforeAmounts:
				w.WriteHeader(http.StatusNotFound)
				_, _ = w.Write([]byte(`{"error":"Not Found","message":"no route answers ` + r.URL.Path + `"}`))
				return
			case strings.HasSuffix(r.URL.Path, "/amounts"):
				_ = json.Unmarshal(body, &moments)
			default:
				_ = json.Unmarshal(body, &messages)
			}
			_, _ = w.Write([]byte(answer))
		}))
		handToken(t, stand.URL, "handed-access-token")
		if _, err := runService(t, "sessions", "report", "--transcript", "../transcript/testdata/project/"+session+".jsonl"); err != nil {
			t.Fatal(err)
		}
		stand.Close()
		route := "/api/v1/sessions/" + session
		if beforeAmounts {
			if len(sent) != 2 || sent[1] != route+"/usage" || len(messages.Messages) == 0 {
				t.Errorf("before amounts, sent %v with %d messages, want the amounts route then the usage route", sent, len(messages.Messages))
			}
			continue
		}
		if len(sent) != 1 || sent[0] != route+"/amounts" || len(moments.Moments) == 0 {
			t.Fatalf("sent %v with %d moments, want the amounts route alone", sent, len(moments.Moments))
		}
		for _, moment := range moments.Moments {
			if len(moment.Amounts) != len(api.TokenKinds) {
				t.Errorf("moment %s sent kinds %v, want every token kind", moment.Key, moment.Amounts)
			}
		}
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
