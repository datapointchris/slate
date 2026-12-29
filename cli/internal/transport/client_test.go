package transport

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// A CLI built after its answer type gained a key asks for that key by name. The API release
// before refuses the cut, so the read is sent again whole, and the whole answer decodes. Each read
// names the answer's spec, so the API counts the CLI among the clients on the current shape.
func TestACutReadNamingAKeyItsAPILacksIsSentAgainWhole(t *testing.T) {
	var asked []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asked = append(asked, r.URL.Query().Get("fields")+" | "+r.Header.Get("Accept"))
		if strings.Contains(r.URL.Query().Get("fields"), "added_later") {
			w.WriteHeader(http.StatusUnprocessableEntity)
			_, _ = w.Write([]byte(`{"message":"'added_later' names no field this route answers.","code":"unknown_field","field":"added_later"}`))
			return
		}
		_, _ = w.Write([]byte(`{"title":"whole","added_later":""}`))
	}))
	t.Cleanup(server.Close)

	var answer struct {
		Title string `json:"title"`
	}
	ctx := CutAnswer(context.Background(), "title,added_later")
	if err := New(server.URL, server.Client()).Get(ctx, "/repos/board", &answer); err != nil {
		t.Fatalf("the read failed: %v", err)
	}
	if answer.Title != "whole" {
		t.Errorf("the read decoded title %q, want the whole answer's", answer.Title)
	}
	want := []string{
		"title,added_later | application/vnd.slate.selected-fields+json, application/json; spec=2; q=0.9",
		" | application/json; spec=2",
	}
	if strings.Join(asked, "\n") != strings.Join(want, "\n") {
		t.Errorf("the API was asked\n%s\nwant\n%s", strings.Join(asked, "\n"), strings.Join(want, "\n"))
	}
}
