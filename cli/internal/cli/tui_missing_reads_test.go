package cli

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"

	"github.com/datapointchris/slate/cli/internal/api"
)

// TestATabNamesTheReadItsAPILacks is the missing-read table: each row opens a tab on an API
// older than this CLI. --once exits on the error naming the read it lacks, and the live tab
// draws that error below the strip, where the rows or the chart would be. A tab reading a
// route that an older API lacks adds its row.
func TestATabNamesTheReadItsAPILacks(t *testing.T) {
	for _, test := range []struct {
		name, view string
		serve      http.HandlerFunc
		lacks      error
		// draws says the tab draws its rows without the read, so --once exits 0 and the strip
		// names the lack.
		draws bool
	}{
		{
			name: "documents listed with no record", view: tabDocuments,
			serve: func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/api/v1/documents" {
					http.NotFound(w, r)
					return
				}
				day := time.Date(2026, 11, 20, 12, 0, 0, 0, time.UTC)
				w.Header().Set("Content-Type", "application/json")
				_ = json.NewEncoder(w).Encode([]api.DocumentSummary{{
					RecordNumber: 4271, Name: "design", Address: "4271/design", Kind: "design", CreatedTS: day,
					Latest: api.DocumentVersionSummary{Version: 1, WrittenBy: "someone", WrittenTS: day},
				}})
			},
			lacks: errDocumentsLackRecord,
		},
		{
			name: "the usage by day", view: tabPursuits,
			serve: func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				switch r.URL.Path {
				case "/api/v1/focus":
					_ = json.NewEncoder(w).Encode(api.FocusStanding{})
				case "/api/v1/pursuits", "/api/v1/focus/history":
					_, _ = w.Write([]byte(`[]`))
				default:
					w.WriteHeader(http.StatusNotFound)
					_, _ = w.Write([]byte(`{"error":"Not Found","message":"no route answers ` + r.URL.Path + `"}`))
				}
			},
			lacks: errFocusUsageUnanswered,
		},
		{
			name: "the queue board", view: tabQueue,
			serve: func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				if r.URL.Path == "/api/v1/focus" {
					_ = json.NewEncoder(w).Encode(api.FocusStanding{})
					return
				}
				w.WriteHeader(http.StatusNotFound)
				_, _ = w.Write([]byte(`{"error":"Not Found","message":"no route answers ` + r.URL.Path + `"}`))
			},
			lacks: errQueueBoardUnanswered,
		},
		{
			name: "the score history, whose path the record route refuses as no number", view: tabQueue, draws: true,
			serve: func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				switch r.URL.Path {
				case "/api/v1/focus":
					_ = json.NewEncoder(w).Encode(api.FocusStanding{})
				case "/api/v1/records/placed-scores":
					w.WriteHeader(http.StatusUnprocessableEntity)
					_, _ = w.Write([]byte(`{"error":"Unprocessable Content","message":"'placed-scores' is not a record number"}`))
				default:
					_, _ = w.Write([]byte(`{}`))
				}
			},
			lacks: errPlacedScoresUnanswered,
		},
		{name: "the shared paths", view: tabPlans, serve: answerAsNoInitiative, lacks: errSharedPathsUnanswered},
		{name: "the default cut's first plan", view: tabRounds, serve: answerAsNoInitiative, lacks: errSharedPathsUnanswered},
		{
			name: "the forecast", view: tabForecast,
			serve: func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(http.StatusNotFound)
				_, _ = w.Write([]byte(`{"error":"Not Found","message":"no route answers ` + r.URL.Path + `"}`))
			},
			lacks: errForecastsUnanswered,
		},
	} {
		t.Run(test.name, func(t *testing.T) {
			server := httptest.NewServer(cuttingByFields(test.serve))
			t.Cleanup(server.Close)

			asService(t, serviceIDP(t).URL, server.URL, serviceSecret)
			_, err := runService(t, "tui", "--view", test.view, "--once")
			if test.draws && err != nil {
				t.Errorf("--once should draw the tab without the read, exited on %v", err)
			}
			if !test.draws && !errors.Is(err, test.lacks) {
				t.Errorf("--once should exit on %q, exited on %v", test.lacks, err)
			}

			client := api.New(server.URL, server.Client())
			writer := newRankAndPinWriter(client)
			in := tabInputs{client: client, writer: writer, initiatives: func() *initiativesBoard {
				return newInitiativesBoard(client, writer, "", boardScope{kind: scopePerBand, perBand: defaultBoardPerBand}, "")
			}}
			tabs, err := openTabs(tuiTabList(in), test.view)
			if err != nil {
				t.Fatal(err)
			}
			tabs.Update(tea.WindowSizeMsg{Width: 150, Height: 40})
			settle(tabs, tabs.Init())
			screen := tabs.View().Content
			if _, below, _ := strings.Cut(screen, "\n"); !strings.Contains(below, test.lacks.Error()) {
				t.Errorf("below the strip, the tab should draw %q:\n%s", test.lacks, screen)
			}
		})
	}
}

// answerAsNoInitiative is an API older than the shared paths. Its initiative route takes
// shared-paths for a record's number and finds none.
func answerAsNoInitiative(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	if r.URL.Path == "/api/v1/pursuits" {
		_, _ = w.Write([]byte(`[]`))
		return
	}
	w.WriteHeader(http.StatusNotFound)
	_, _ = w.Write([]byte(`{"error":"Not Found","message":"no initiative ` + strings.TrimPrefix(r.URL.Path, "/api/v1/initiatives/") + `"}`))
}
