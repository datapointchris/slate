package api

import (
	"context"
	"net/http"
	"net/url"
	"strconv"
	"strings"

	"github.com/datapointchris/slate/cli/internal/transport"
)

// ArtifactWriteInput is one version's bytes for PUT /artifacts/{record}/{name}, the media type
// they are sent under, and what the API records beside them. BuiltTo is the address of the
// version they were built to, as 6649/home-page@2, and nil names none.
type ArtifactWriteInput struct {
	Content     []byte
	ContentType string
	BuiltTo     *string
	Session     *string
	Host        *string
}

// ArtifactContent is one version's bytes, with the media type and the digest the API answered.
type ArtifactContent struct {
	Bytes       []byte
	ContentType string
	// Digest is the answer's ETag without its quotes or a weak W/ prefix, the version's
	// content_digest. A proxy that compressed the answer weakened the tag, and the client
	// decompressed the bytes, so the digest still names them.
	Digest string
}

func artifactPath(record, name string) string {
	return "/artifacts/" + url.PathEscape(record) + "/" + url.PathEscape(name)
}

// ArtifactContentPath is where the API serves one version's bytes, below /api/v1.
func ArtifactContentPath(record, name string, version int) string {
	return artifactPath(record, name) + "/versions/" + strconv.Itoa(version) + "/content"
}

// WriteArtifact writes the artifact's next version from in.Content, creating it on its first.
func (c *Client) WriteArtifact(ctx context.Context, record, name string, in ArtifactWriteInput) (ArtifactWritten, error) {
	query := url.Values{}
	for key, value := range map[string]*string{"built_to": in.BuiltTo, "session": in.Session, "host": in.Host} {
		if value != nil {
			query.Set(key, *value)
		}
	}
	var written ArtifactWritten
	body := transport.RawBody{ContentType: in.ContentType, Bytes: in.Content}
	if err := c.Send(ctx, http.MethodPut, withQuery(artifactPath(record, name), query), body, &written); err != nil {
		return ArtifactWritten{}, err
	}
	return written, nil
}

// ListArtifacts returns each artifact on record with its newest version, and on each of an
// initiative's issues where withIssues asks.
func (c *Client) ListArtifacts(ctx context.Context, record string, withIssues bool, limit *int) ([]ListedArtifact, error) {
	query := url.Values{"record": {record}}
	if withIssues {
		query.Set("with_issues", "true")
	}
	applyLimit(query, limit)
	artifacts := []ListedArtifact{}
	if err := c.Get(ctx, withQuery("/artifacts", query), &artifacts); err != nil {
		return nil, err
	}
	return artifacts, nil
}

// GetArtifact returns the artifact and every version, oldest first, without their bytes.
func (c *Client) GetArtifact(ctx context.Context, record, name string) (Artifact, error) {
	var artifact Artifact
	if err := c.Get(ctx, artifactPath(record, name), &artifact); err != nil {
		return Artifact{}, err
	}
	return artifact, nil
}

// GetArtifactContent returns one version's bytes as the API stored them.
func (c *Client) GetArtifactContent(ctx context.Context, record, name string, version int) (ArtifactContent, error) {
	var answer transport.RawAnswer
	if err := c.Get(ctx, ArtifactContentPath(record, name, version), &answer); err != nil {
		return ArtifactContent{}, err
	}
	tag := strings.TrimPrefix(answer.Header.Get("ETag"), "W/")
	if unquoted, err := strconv.Unquote(tag); err == nil {
		tag = unquoted
	}
	return ArtifactContent{Bytes: answer.Bytes, ContentType: answer.Header.Get("Content-Type"), Digest: tag}, nil
}
