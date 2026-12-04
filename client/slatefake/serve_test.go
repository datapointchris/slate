package slatefake_test

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"

	slateclient "github.com/datapointchris/slate/client"
	"github.com/datapointchris/slate/client/slatefake"
)

type answers struct {
	slateclient.StrictServerInterface
}

func (answers) IssuesReadOne(_ context.Context, r slateclient.IssuesReadOneRequestObject) (slateclient.IssuesReadOneResponseObject, error) {
	return slateclient.IssuesReadOne200JSONResponse{Number: 42, Title: "read " + r.ID}, nil
}

func TestAnsweredRouteDecodesAndUnansweredRouteAnswers501(t *testing.T) {
	server := slatefake.Serve(t, answers{})
	client, err := slateclient.NewClientWithResponses(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	read, err := client.IssuesReadOneWithResponse(context.Background(), "42", nil)
	if err != nil || read.JSON200 == nil || read.JSON200.Title != "read 42" {
		t.Fatalf("read %v, %v", read, err)
	}
	list, err := client.IssuesReadManyWithResponse(context.Background(), nil)
	if err != nil || list.StatusCode() != http.StatusNotImplemented {
		t.Fatalf("list %v, %v", list, err)
	}
	var body map[string]string
	_ = json.Unmarshal(list.Body, &body)
	t.Log(body["message"])
}
