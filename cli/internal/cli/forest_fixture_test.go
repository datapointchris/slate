package cli

import (
	"context"
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"

	"github.com/datapointchris/slate/cli/internal/workforest"
)

// testStubEnv names the tool the test binary stands in for when a stub on
// PATH runs it, so the forest verbs' tests need none of dotfiles' worktree,
// gh or fleet.
const (
	testStubEnv    = "SLATE_CLI_TEST_STUB"
	ghStubStateEnv = "SLATE_CLI_TEST_GH_STATE"
)

// runTestStub is the test binary run as the stub named.
func runTestStub(name string, args []string) int {
	var err error
	switch name {
	case "worktree":
		err = stubWorktree(args)
	case "gh":
		err = stubGH(args)
	case "fleet":
		err = stubFleet(args)
	default:
		err = fmt.Errorf("no stub %s", name)
	}
	if err != nil {
		_, _ = fmt.Fprintln(os.Stderr, "  ✗ "+err.Error())
		return 1
	}
	return 0
}

// gitRepositoryVariables is what `git rev-parse --local-env-vars` prints: each
// variable naming a repo that git exports to a hook it runs.
var gitRepositoryVariables = []string{
	"GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY",
	"GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
	"GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
}

// forestFixture is a bare origin and a checkout of each named repo, a registry
// naming them, a worktree root, and the stubs on PATH.
type forestFixture struct {
	dir       string
	names     []string
	checkouts map[string]string
}

func newForestFixture(t *testing.T, names ...string) *forestFixture {
	t.Helper()
	fx := &forestFixture{dir: t.TempDir(), names: names, checkouts: map[string]string{}}
	// A commit hook runs this suite with git's repository variables naming the
	// repo being committed in, so the fixture's git would write into its index.
	for _, name := range gitRepositoryVariables {
		t.Setenv(name, "")
		if err := os.Unsetenv(name); err != nil {
			t.Fatal(err)
		}
	}
	empty, hooks := filepath.Join(fx.dir, "gitconfig"), filepath.Join(fx.dir, "no-hooks")
	writeFile(t, empty, "")
	if err := os.MkdirAll(hooks, 0o755); err != nil {
		t.Fatal(err)
	}
	for name, value := range map[string]string{
		"GIT_CONFIG_GLOBAL": empty, "GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": hooks,
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
		"WORKTREE_ROOT": filepath.Join(fx.dir, "worktrees"), ghStubStateEnv: filepath.Join(fx.dir, "gh.json"),
	} {
		t.Setenv(name, value)
	}
	var registry struct {
		Repos []map[string]string `json:"repos"`
	}
	for _, name := range names {
		origin, checkout := filepath.Join(fx.dir, "origins", name+".git"), filepath.Join(fx.dir, "checkouts", name)
		gitIn(t, "", "init", "--quiet", "--bare", "-b", "main", origin)
		gitIn(t, "", "init", "--quiet", "-b", "main", checkout)
		writeFile(t, filepath.Join(checkout, "README.md"), name+"\n")
		gitIn(t, checkout, "add", "README.md")
		gitIn(t, checkout, "commit", "--quiet", "-m", "chore: start "+name)
		gitIn(t, checkout, "remote", "add", "origin", origin)
		gitIn(t, checkout, "push", "--quiet", "-u", "origin", "main")
		gitIn(t, checkout, "remote", "set-head", "origin", "main")
		fx.checkouts[name] = checkout
		registry.Repos = append(registry.Repos, map[string]string{"name": name, "path": checkout})
	}
	raw, err := json.Marshal(registry)
	if err != nil {
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(fx.dir, "repos.json"), string(raw))
	t.Setenv("SLATE_REPOS_REGISTRY", filepath.Join(fx.dir, "repos.json"))

	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(fx.dir, "bin")
	for _, tool := range []string{"worktree", "gh", "fleet"} {
		script := fmt.Sprintf("#!/bin/sh\n%s=%s exec %q \"$@\"\n", testStubEnv, tool, binary)
		writeFile(t, filepath.Join(bin, tool), script)
		if err := os.Chmod(filepath.Join(bin, tool), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	return fx
}

// lay builds the forest labeled label from every checkout, as slate issues start does.
func (fx *forestFixture) lay(t *testing.T, label, slug string) *workforest.Root {
	t.Helper()
	footprint := workforest.Footprint{Schema: workforest.FootprintSchema, Label: label}
	for _, name := range fx.names {
		footprint.Members = append(footprint.Members, workforest.Member{Name: name, Checkout: fx.checkouts[name], Paths: []string{}})
	}
	laid, err := workforest.Lay(context.Background(), slug, "", footprint)
	if err != nil {
		t.Fatal(err)
	}
	return laid.Root
}

// commit writes file in dir and commits it as subject.
func commit(t *testing.T, dir, file, subject string) {
	t.Helper()
	writeFile(t, filepath.Join(dir, file), subject+"\n")
	gitIn(t, dir, "add", file)
	gitIn(t, dir, "commit", "--quiet", "-m", subject)
}

func gitIn(t *testing.T, dir string, args ...string) string {
	t.Helper()
	if dir != "" {
		args = append([]string{"-C", dir}, args...)
	}
	out, err := exec.CommandContext(context.Background(), "git", args...).CombinedOutput()
	if err != nil {
		t.Fatalf("git %s: %v\n%s", strings.Join(args, " "), err, out)
	}
	return strings.TrimSpace(string(out))
}

func writeFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

func git(dir string, args ...string) (string, error) {
	out, err := exec.CommandContext(context.Background(), "git", append([]string{"-C", dir}, args...)...).CombinedOutput()
	if err != nil {
		return "", fmt.Errorf("git %s: %w: %s", strings.Join(args, " "), err, out)
	}
	return strings.TrimSpace(string(out)), nil
}

// stubWorktree lays out, pushes and orders a forest as dotfiles' worktree
// does, printing what it prints. Its order is the footprint's reversed,
// recorded as the first member requiring the last, so a caller that follows it
// is told apart from one that keeps the footprint's order.
func stubWorktree(args []string) error {
	if len(args) < 2 || args[0] != "forest" {
		return fmt.Errorf("the worktree stub runs forest verbs, not %v", args)
	}
	root := ""
	if at := slices.IndexFunc(args[2:], func(arg string) bool { return !strings.HasPrefix(arg, "--") }); at >= 0 {
		root = args[2+at]
	}
	switch args[1] {
	case "new":
		return stubForestNew(args[2], args[3:])
	case "push":
		footprint, err := workforest.Read(root)
		if err != nil {
			return err
		}
		for _, name := range footprint.Names() {
			branch, err := git(footprint.Dir(name), "rev-parse", "--abbrev-ref", "HEAD")
			if err != nil {
				return err
			}
			if _, err := git(footprint.Dir(name), "push", "--quiet", "--set-upstream", "origin", branch); err != nil {
				return fmt.Errorf("%s: pushing %s failed\n%w", name, branch, err)
			}
			_, _ = fmt.Fprintf(os.Stderr, "  ✓ %s: pushed %s\n", name, branch)
		}
		return nil
	case "order":
		footprint, err := workforest.Read(root)
		if err != nil {
			return err
		}
		names := footprint.Names()
		requirements := []workforest.Requirement{}
		if len(names) > 1 {
			library := names[len(names)-1]
			requirements = append(requirements, workforest.Requirement{
				Member: names[0], Sibling: library, Manifest: "pyproject.toml", Module: library,
				Language: "python", DeclaredIn: "pyproject.toml", Nested: []string{},
			})
		}
		slices.Reverse(names)
		record, err := json.Marshal(map[string]any{
			"schema_version": workforest.RecordSchemaVersion, "root": root, "members": names, "requirements": requirements,
		})
		if err != nil {
			return err
		}
		_, _ = fmt.Println(string(record))
		return nil
	}
	return fmt.Errorf("the worktree stub has no forest %s", args[1])
}

func stubForestNew(slug string, flags []string) error {
	root := filepath.Join(workforest.ForestsDir(), slug)
	if at := slices.Index(flags, "--at"); at >= 0 {
		root = flags[at+1]
	}
	raw, err := io.ReadAll(os.Stdin)
	if err != nil {
		return err
	}
	var given workforest.Footprint
	if err := json.Unmarshal(raw, &given); err != nil {
		return err
	}
	if standing, err := workforest.Read(root); err == nil {
		for _, member := range standing.Footprint.Members {
			if !slices.ContainsFunc(given.Members, func(m workforest.Member) bool { return m.Name == member.Name }) {
				given.Members = append(given.Members, member)
			}
		}
	}
	for _, member := range given.Members {
		path := filepath.Join(root, member.Name)
		if _, err := os.Stat(path); err == nil {
			continue
		}
		if _, err := git(member.Checkout, "worktree", "add", "--quiet", path, "-b", slug, "origin/main"); err != nil {
			return err
		}
		_, _ = fmt.Fprintf(os.Stderr, "  ✓ %s: cut %s from %s, on %s\n", member.Name, path, member.Checkout, slug)
	}
	out, err := json.Marshal(given)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(root, workforest.FootprintFile), out, 0o600); err != nil {
		return err
	}
	_, _ = fmt.Println(root)
	return nil
}

// stubFleet records each call beside the gh stub's state, one JSON line of its arguments each.
func stubFleet(args []string) error {
	raw, err := json.Marshal(args)
	if err != nil {
		return err
	}
	calls, err := os.OpenFile(fleetCallsPath(), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err := calls.Write(append(raw, '\n')); err != nil {
		_ = calls.Close()
		return err
	}
	return calls.Close()
}

func fleetCallsPath() string {
	return filepath.Join(filepath.Dir(os.Getenv(ghStubStateEnv)), "fleet-calls.jsonl")
}

// readFleetCalls is every call the fleet stub recorded, oldest first.
func readFleetCalls(t *testing.T) [][]string {
	t.Helper()
	raw, err := os.ReadFile(fleetCallsPath())
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	var calls [][]string
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var call []string
		if err := json.Unmarshal([]byte(line), &call); err != nil {
			t.Fatal(err)
		}
		calls = append(calls, call)
	}
	return calls
}

// ghPullRequest is one pull request the gh stub keeps, by its repo's origin name.
type ghPullRequest struct {
	Repo             string `json:"repo"`
	Number           int    `json:"number"`
	URL              string `json:"url"`
	Title            string `json:"title"`
	State            string `json:"state"`
	Body             string `json:"body"`
	HeadRefName      string `json:"headRefName"`
	HeadRefOid       string `json:"headRefOid"`
	MergeStateStatus string `json:"mergeStateStatus"`
	IsDraft          bool   `json:"isDraft"`
	MergeCommit      *struct {
		Oid string `json:"oid"`
	} `json:"mergeCommit"`
	Comments []ghComment `json:"comments"`
}

type ghComment struct {
	Body string `json:"body"`
}

// ghState is what the gh stub keeps between runs: every pull request, and each repo in the order its pull request merged.
type ghState struct {
	PullRequests []*ghPullRequest `json:"pull_requests"`
	Merged       []string         `json:"merged"`
}

func readGHState(t *testing.T) ghState {
	t.Helper()
	state, err := loadGHState()
	if err != nil {
		t.Fatal(err)
	}
	return state
}

func writeGHState(t *testing.T, state ghState) {
	t.Helper()
	raw, err := json.Marshal(state)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(os.Getenv(ghStubStateEnv), raw, 0o600); err != nil {
		t.Fatal(err)
	}
}

func loadGHState() (ghState, error) {
	var state ghState
	raw, err := os.ReadFile(os.Getenv(ghStubStateEnv))
	if os.IsNotExist(err) {
		return state, nil
	}
	if err != nil {
		return state, err
	}
	err = json.Unmarshal(raw, &state)
	return state, err
}

// stubGH answers the gh pr verbs the forest verbs send, for the repo whose checkout it runs in.
func stubGH(args []string) error {
	if len(args) < 2 || args[0] != "pr" {
		return fmt.Errorf("the gh stub answers pr verbs, not %v", args)
	}
	origin, err := git(".", "remote", "get-url", "origin")
	if err != nil {
		return err
	}
	repo := strings.TrimSuffix(filepath.Base(origin), ".git")
	state, err := loadGHState()
	if err != nil {
		return err
	}
	flag := func(name string) string {
		if at := slices.Index(args, name); at >= 0 && at+1 < len(args) {
			return args[at+1]
		}
		return ""
	}
	find := func() (*ghPullRequest, error) {
		number, err := strconv.Atoi(args[2])
		if err != nil {
			return nil, err
		}
		for _, pr := range state.PullRequests {
			if pr.Repo == repo && pr.Number == number {
				return pr, nil
			}
		}
		return nil, fmt.Errorf("no pull request %s#%d", repo, number)
	}
	switch args[1] {
	case "list":
		found := []*ghPullRequest{}
		for _, pr := range state.PullRequests {
			if pr.Repo == repo && pr.HeadRefName == flag("--head") {
				found = append(found, pr)
			}
		}
		return json.NewEncoder(os.Stdout).Encode(found)
	case "view":
		pr, err := find()
		if err != nil {
			return err
		}
		return json.NewEncoder(os.Stdout).Encode(pr)
	case "create":
		body, err := io.ReadAll(os.Stdin)
		if err != nil {
			return err
		}
		head, err := git(".", "rev-parse", flag("--head"))
		if err != nil {
			return err
		}
		number := 1
		for _, pr := range state.PullRequests {
			if pr.Repo == repo {
				number++
			}
		}
		pr := &ghPullRequest{
			Repo: repo, Number: number, URL: fmt.Sprintf("https://github.example/%s/pull/%d", repo, number), Title: flag("--title"),
			State: "OPEN", Body: string(body), HeadRefName: flag("--head"), HeadRefOid: head, MergeStateStatus: "CLEAN",
			IsDraft: slices.Contains(args, "--draft"),
		}
		state.PullRequests = append(state.PullRequests, pr)
		_, _ = fmt.Println(pr.URL)
	case "edit":
		pr, err := find()
		if err != nil {
			return err
		}
		body, err := io.ReadAll(os.Stdin)
		if err != nil {
			return err
		}
		pr.Body = string(body)
	case "merge":
		pr, err := find()
		if err != nil {
			return err
		}
		if pr.State != "OPEN" || pr.HeadRefOid != flag("--match-head-commit") {
			return fmt.Errorf("%s#%d is %s at %s, so it does not merge", repo, pr.Number, pr.State, pr.HeadRefOid)
		}
		pr.State = "MERGED"
		pr.MergeCommit = &struct {
			Oid string `json:"oid"`
		}{fmt.Sprintf("%x", sha1.Sum([]byte(pr.URL)))}
		state.Merged = append(state.Merged, repo)
	default:
		return fmt.Errorf("the gh stub has no pr %s", args[1])
	}
	raw, err := json.Marshal(state)
	if err != nil {
		return err
	}
	return os.WriteFile(os.Getenv(ghStubStateEnv), raw, 0o600)
}
