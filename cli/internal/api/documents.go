package api

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strconv"
)

// DocumentKinds is what a document's --kind accepts.
var DocumentKinds = []string{"research", "design", "plan", "review", "retro", "review-round"}

// DocumentKindReviewRound is the record of one fleet review round over an
// issue's pull requests, which the fleet daemon writes as round-<k>.
const DocumentKindReviewRound = "review-round"

// DocumentWriteInput is the body for PUT /documents/{record}/{name}. Kind is
// needed to create the document, and must be its own when given after. Fields
// is a JSON object kept beside the body, and nil sends none.
type DocumentWriteInput struct {
	Body    string          `json:"body"`
	Fields  json.RawMessage `json:"fields,omitempty"`
	Kind    *string         `json:"kind,omitempty"`
	Session *string         `json:"session,omitempty"`
	Host    *string         `json:"host,omitempty"`
}

func documentPath(record, name string) string {
	return "/documents/" + url.PathEscape(record) + "/" + url.PathEscape(name)
}

// RecordLimitMost is the largest record_limit that a list read may ask for. The API
// owns it, and TestVocabularies_EachCopyHoldsWhatTheAPITakes holds this copy level.
const RecordLimitMost = 500

// DocumentFilter narrows a document list. Record names one record. RecordLimit
// keeps the documents on that many records, the newest written first, and nil
// leaves the API's default.
type DocumentFilter struct {
	Record      string
	RecordLimit *int
}

// DocumentList is one read of the document list. TotalRecords counts every
// record holding a matching document. It is nil where the API sent no count,
// which an API older than the record bound does. ListedRecords counts the
// records the read's documents sit on, which a read cut to --fields may not
// show. It is nil where the API sent no count.
type DocumentList struct {
	Documents     []ListedDocument
	TotalRecords  *int
	ListedRecords *int
}

// totalRecordsHeader carries a document list's count of records, and
// listedRecordsHeader the count its answer holds.
const (
	totalRecordsHeader  = "X-Total-Records"
	listedRecordsHeader = "X-Listed-Records"
)

// ListDocuments returns documents with their record and latest version, the
// most recently written first.
func (c *Client) ListDocuments(ctx context.Context, filter DocumentFilter, limit *int) (DocumentList, error) {
	query := url.Values{}
	if filter.Record != "" {
		query.Set("record", filter.Record)
	}
	if filter.RecordLimit != nil {
		query.Set("record_limit", strconv.Itoa(*filter.RecordLimit))
	}
	applyLimit(query, limit)
	var list DocumentList
	header, err := c.GetWithHeader(ctx, withQuery("/documents", query), &list.Documents)
	if err != nil {
		return DocumentList{}, err
	}
	for name, count := range map[string]**int{totalRecordsHeader: &list.TotalRecords, listedRecordsHeader: &list.ListedRecords} {
		if raw := header.Get(name); raw != "" {
			value, err := strconv.Atoi(raw)
			if err != nil {
				return DocumentList{}, fmt.Errorf("read the API's %s %q: %w", name, raw, err)
			}
			*count = &value
		}
	}
	return list, nil
}

// GetDocument returns one version of a document, the latest when version is
// nil, with its line comments placed on it.
func (c *Client) GetDocument(ctx context.Context, record, name string, version *int) (Document, error) {
	query := url.Values{}
	if version != nil {
		query.Set("version", strconv.Itoa(*version))
	}
	var document Document
	if err := c.Get(ctx, withQuery(documentPath(record, name), query), &document); err != nil {
		return Document{}, err
	}
	return document, nil
}

// WriteDocument writes the document's next version, creating it on its first.
func (c *Client) WriteDocument(ctx context.Context, record, name string, in DocumentWriteInput) (DocumentWritten, error) {
	var written DocumentWritten
	if err := c.Send(ctx, http.MethodPut, documentPath(record, name), in, &written); err != nil {
		return DocumentWritten{}, err
	}
	return written, nil
}
