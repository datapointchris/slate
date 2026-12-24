// Package pullrequests reads and writes one repo's pull requests through gh,
// run in a checkout of the repo so gh names the repo from its remote.
package pullrequests

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

// The states gh reads a pull request as, and the merge state that lets one merge.
const (
	StateOpen   = "OPEN"
	StateMerged = "MERGED"
	Clean       = "CLEAN"
	// Unknown is a merge state GitHub has not computed yet since the base moved.
	Unknown = "UNKNOWN"
)

// fields is what every read asks gh for.
const fields = "number,url,state,body,headRefName,headRefOid,mergeStateStatus,mergeCommit"

// PullRequest is one pull request as gh's --json gives it.
type PullRequest struct {
	Number           int    `json:"number"`
	URL              string `json:"url"`
	State            string `json:"state"`
	Body             string `json:"body"`
	HeadRefName      string `json:"headRefName"`
	HeadRefOid       string `json:"headRefOid"`
	MergeStateStatus string `json:"mergeStateStatus"`
	MergeCommit      *struct {
		Oid string `json:"oid"`
	} `json:"mergeCommit"`
}

// MergedAs is the merge commit of a merged pull request, or empty.
func (p PullRequest) MergedAs() string {
	if p.MergeCommit == nil {
		return ""
	}
	return p.MergeCommit.Oid
}

// Repo is gh run in Dir, a checkout of one repo.
type Repo struct {
	Dir string
}

// OnBranch is every pull request whose head is branch, in any state, newest first.
func (r Repo) OnBranch(ctx context.Context, branch string) ([]PullRequest, error) {
	out, err := r.gh(ctx, nil, "pr", "list", "--head", branch, "--state", "all", "--json", fields)
	if err != nil {
		return nil, err
	}
	var found []PullRequest
	if err := json.Unmarshal(out, &found); err != nil {
		return nil, fmt.Errorf("reading gh pr list: %w", err)
	}
	return found, nil
}

// View reads one pull request.
func (r Repo) View(ctx context.Context, number int) (PullRequest, error) {
	out, err := r.gh(ctx, nil, "pr", "view", strconv.Itoa(number), "--json", fields)
	if err != nil {
		return PullRequest{}, err
	}
	var found PullRequest
	if err := json.Unmarshal(out, &found); err != nil {
		return PullRequest{}, fmt.Errorf("reading gh pr view: %w", err)
	}
	return found, nil
}

// Comments is the body of each comment on a pull request's conversation, oldest first.
func (r Repo) Comments(ctx context.Context, number int) ([]string, error) {
	out, err := r.gh(ctx, nil, "pr", "view", strconv.Itoa(number), "--json", "comments")
	if err != nil {
		return nil, err
	}
	var found struct {
		Comments []struct {
			Body string `json:"body"`
		} `json:"comments"`
	}
	if err := json.Unmarshal(out, &found); err != nil {
		return nil, fmt.Errorf("reading gh pr view: %w", err)
	}
	bodies := make([]string, len(found.Comments))
	for i, comment := range found.Comments {
		bodies[i] = comment.Body
	}
	return bodies, nil
}

// Create opens a pull request from branch onto the repo's default branch, as a draft where draft holds, and answers its URL.
func (r Repo) Create(ctx context.Context, branch, title, body string, draft bool) (string, error) {
	args := []string{"pr", "create", "--head", branch, "--title", title, "--body-file", "-"}
	if draft {
		args = append(args, "--draft")
	}
	out, err := r.gh(ctx, strings.NewReader(body), args...)
	if err != nil {
		return "", err
	}
	words := strings.Fields(string(out))
	if len(words) == 0 {
		return "", errors.New("gh pr create printed no URL")
	}
	return words[len(words)-1], nil
}

// EditBody replaces a pull request's body.
func (r Repo) EditBody(ctx context.Context, number int, body string) error {
	_, err := r.gh(ctx, strings.NewReader(body), "pr", "edit", strconv.Itoa(number), "--body-file", "-")
	return err
}

// Merge merges a pull request as a merge commit, and GitHub refuses it where
// the pull request's head is another commit than head.
func (r Repo) Merge(ctx context.Context, number int, head string) error {
	_, err := r.gh(ctx, nil, "pr", "merge", strconv.Itoa(number), "--merge", "--match-head-commit", head)
	return err
}

func (r Repo) gh(ctx context.Context, stdin *strings.Reader, args ...string) ([]byte, error) {
	var stdout, stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, "gh", args...)
	cmd.Dir, cmd.Stdout, cmd.Stderr = r.Dir, &stdout, &stderr
	if stdin != nil {
		cmd.Stdin = stdin
	}
	cmd.WaitDelay = time.Second
	err := cmd.Run()
	if errors.Is(err, exec.ErrNotFound) {
		return nil, errors.New("gh is not on PATH, and every pull request is opened and merged through it")
	}
	if err != nil {
		return nil, fmt.Errorf("gh %s: %w: %s", strings.Join(args[:2], " "), err, strings.TrimSpace(stderr.String()))
	}
	return stdout.Bytes(), nil
}
