// Package workforest reads and drives a workforest: one worktree of each repo a
// change reaches, all on one branch, under one root that `worktree forest` lays
// out. The root's .footprint.json names the members and carries the caller's
// label, which slate sets to the issue's number, so a forest is found again by
// its issue whatever its branch is called.
package workforest

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// FootprintFile is the file at a root naming its members, in schema FootprintSchema.
const (
	FootprintFile   = ".footprint.json"
	FootprintSchema = 1
)

// Member is one repo a forest carries: its directory under the root, the
// checkout its worktree is cut from, and the paths the change makes there.
type Member struct {
	Name     string   `json:"name"`
	Checkout string   `json:"checkout"`
	Paths    []string `json:"paths"`
}

// Footprint is what .footprint.json holds, as dotfiles' worktree reads it.
type Footprint struct {
	Schema  int      `json:"schema"`
	Label   string   `json:"label"`
	Members []Member `json:"members"`
}

// Root is a forest standing on disk.
type Root struct {
	Path      string
	Footprint Footprint
}

// ForestsDir is where worktree keeps every forest by its slug, a root that
// --at placed elsewhere as a link there.
func ForestsDir() string {
	root := os.Getenv("WORKTREE_ROOT")
	if root == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return ""
		}
		root = filepath.Join(home, ".worktrees")
	}
	return filepath.Join(root, "forests")
}

// Read is the forest at path, or an error where no footprint there parses.
func Read(path string) (*Root, error) {
	raw, err := os.ReadFile(filepath.Join(path, FootprintFile))
	if err != nil {
		return nil, err
	}
	var footprint Footprint
	if err := json.Unmarshal(raw, &footprint); err != nil {
		return nil, fmt.Errorf("parsing %s: %w", filepath.Join(path, FootprintFile), err)
	}
	return &Root{Path: path, Footprint: footprint}, nil
}

// Find is the forest whose label is label: the one the working directory
// stands in, else one under ForestsDir. It answers nil where none is.
func Find(label string) (*Root, error) {
	if dir, err := os.Getwd(); err == nil {
		for ; ; dir = filepath.Dir(dir) {
			if root, err := Read(dir); err == nil && root.Footprint.Label == label {
				return root, nil
			}
			if filepath.Dir(dir) == dir {
				break
			}
		}
	}
	entries, err := os.ReadDir(ForestsDir())
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var found []*Root
	for _, entry := range entries {
		root, err := Read(filepath.Join(ForestsDir(), entry.Name()))
		if err == nil && root.Footprint.Label == label {
			found = append(found, root)
		}
	}
	switch len(found) {
	case 0:
		return nil, nil
	case 1:
		return found[0], nil
	}
	paths := make([]string, len(found))
	for i, root := range found {
		paths[i] = root.Path
	}
	return nil, fmt.Errorf("%d forests carry label %s: %s; drop all but one with worktree forest drop", len(found), label, strings.Join(paths, ", "))
}

var notSlugged = regexp.MustCompile(`[^a-z0-9]+`)

// slugLength is the longest slug Slug cuts, at a word's end.
const slugLength = 48

// Slug is a branch name for a change titled title: its words, lowercase and
// hyphenated, cut at a word's end. It names the work and never the issue's
// number, as a branch does.
func Slug(title string) string {
	words := strings.Split(strings.Trim(notSlugged.ReplaceAllString(strings.ToLower(title), "-"), "-"), "-")
	slug := ""
	for _, word := range words {
		if word == "" {
			continue
		}
		next := word
		if slug != "" {
			next = slug + "-" + word
		}
		if len(next) > slugLength && slug != "" {
			break
		}
		slug = next
	}
	if slug == "" {
		return "change"
	}
	return slug
}

// Slugged is the slug a standing root goes by, and the root --at names where
// it stands outside ForestsDir, as worktree forest new takes them.
func (r *Root) Slugged() (slug, at string) {
	slug = filepath.Base(r.Path)
	if filepath.Join(ForestsDir(), slug) == r.Path {
		return slug, ""
	}
	return slug, r.Path
}

// Laid is a forest after Lay, and each member Lay cut a tree of.
type Laid struct {
	Root  *Root
	Added []string
}

// Lay builds a forest from footprint, or adds each member missing from the
// one standing at the same slug, with worktree forest new. at is empty for a
// root under ForestsDir.
func Lay(ctx context.Context, slug, at string, footprint Footprint) (Laid, error) {
	standing := filepath.Join(ForestsDir(), slug)
	if at != "" {
		standing = at
	}
	before := &Root{Path: standing}
	var added []string
	for _, member := range footprint.Members {
		if !before.Has(member.Name) {
			added = append(added, member.Name)
		}
	}
	raw, err := json.Marshal(footprint)
	if err != nil {
		return Laid{}, err
	}
	args := []string{"forest", "new", slug, "--footprint", "-"}
	if at != "" {
		args = append(args, "--at", at)
	}
	out, err := runWorktree(ctx, "", bytes.NewReader(raw), args...)
	if err != nil {
		return Laid{}, err
	}
	path := lastLine(out.stdout)
	if path == "" {
		return Laid{}, fmt.Errorf("worktree forest new printed no root\n%s", out.stderr)
	}
	root, err := Read(path)
	if err != nil {
		return Laid{}, err
	}
	return Laid{Root: root, Added: added}, nil
}

// Dir is a member's tree under the root.
func (r *Root) Dir(member string) string { return filepath.Join(r.Path, member) }

// Has reports whether a tree of member stands under the root.
func (r *Root) Has(member string) bool {
	_, err := os.Stat(filepath.Join(r.Dir(member), ".git"))
	return err == nil
}

// Names is each member the root's footprint names, in its order.
func (r *Root) Names() []string {
	names := make([]string, len(r.Footprint.Members))
	for i, member := range r.Footprint.Members {
		names[i] = member.Name
	}
	return names
}

// Git runs git in a member's tree and answers what it printed, trimmed.
func (r *Root) Git(ctx context.Context, member string, args ...string) (string, error) {
	var stdout, stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, "git", append([]string{"-C", r.Dir(member)}, args...)...)
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	cmd.WaitDelay = time.Second
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("%s: git %s: %w: %s", member, strings.Join(args, " "), err, strings.TrimSpace(stderr.String()))
	}
	return strings.TrimSpace(stdout.String()), nil
}

// Base is the ref of origin's default branch in a member, as origin/HEAD names it.
func (r *Root) Base(ctx context.Context, member string) (string, error) {
	if ref, err := r.Git(ctx, member, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"); err == nil && ref != "" {
		return ref, nil
	}
	for _, ref := range []string{"origin/main", "origin/master"} {
		if _, err := r.Git(ctx, member, "rev-parse", "--verify", "--quiet", ref); err == nil {
			return ref, nil
		}
	}
	return "", fmt.Errorf("%s: origin names no default branch; git remote set-head origin --auto sets it", member)
}

// Branch is the branch a member's tree holds.
func (r *Root) Branch(ctx context.Context, member string) (string, error) {
	return r.Git(ctx, member, "rev-parse", "--abbrev-ref", "HEAD")
}

// Head is the commit a member's tree holds.
func (r *Root) Head(ctx context.Context, member string) (string, error) {
	return r.Git(ctx, member, "rev-parse", "HEAD")
}

// Ahead is how many commits a member's branch holds that origin's default branch lacks.
func (r *Root) Ahead(ctx context.Context, member string) (int, error) {
	base, err := r.Base(ctx, member)
	if err != nil {
		return 0, err
	}
	count, err := r.Git(ctx, member, "rev-list", "--count", base+"..HEAD")
	if err != nil {
		return 0, err
	}
	return strconv.Atoi(count)
}

// Subjects is the subject of each commit a member's branch holds past origin's default branch, oldest first.
func (r *Root) Subjects(ctx context.Context, member string) ([]string, error) {
	base, err := r.Base(ctx, member)
	if err != nil {
		return nil, err
	}
	log, err := r.Git(ctx, member, "log", "--reverse", "--format=%s", base+"..HEAD")
	if err != nil || log == "" {
		return nil, err
	}
	return strings.Split(log, "\n"), nil
}

// Diff writes a member's commits past origin's default branch to w, each
// path named from the root as <member>/<path>.
func (r *Root) Diff(ctx context.Context, member string, w io.Writer) error {
	base, err := r.Base(ctx, member)
	if err != nil {
		return err
	}
	var stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, "git", "-C", r.Dir(member), "--no-pager", "diff",
		"--src-prefix=a/"+member+"/", "--dst-prefix=b/"+member+"/", base+"...HEAD")
	cmd.Stdout, cmd.Stderr = w, &stderr
	cmd.WaitDelay = time.Second
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s: git diff: %w: %s", member, err, strings.TrimSpace(stderr.String()))
	}
	return nil
}

// Requirement is one member's manifest requiring a module a sibling declares,
// as worktree forest order names it.
type Requirement struct {
	Member, Sibling string
	// Manifest is the requiring go.mod or pyproject.toml, from the member's root.
	Manifest string
	Module   string
}

// Order is the members in require order, libraries first, and each requirement that set it.
type Order struct {
	Members      []string
	Requirements []Requirement
}

var requirementLine = regexp.MustCompile(`^(\S+) requires (\S+): (\S+) names (\S+)$`)

// Order runs worktree forest order on the root.
func (r *Root) Order(ctx context.Context) (Order, error) {
	out, err := runWorktree(ctx, "", nil, "forest", "order", r.Path)
	if err != nil {
		return Order{}, err
	}
	order := Order{Members: lines(out.stdout)}
	for _, line := range lines(out.stderr) {
		_, said := marked(line)
		if found := requirementLine.FindStringSubmatch(said); found != nil {
			order.Requirements = append(order.Requirements, Requirement{
				Member: found[1], Sibling: found[2], Manifest: strings.TrimPrefix(found[3], found[1]+"/"), Module: found[4],
			})
		}
	}
	return order, nil
}

// Pushed is what worktree forest push did before it ended: each member it
// pushed in order, and the member whose push git refused with what git said.
type Pushed struct {
	Members []string
	// Pinned is each member's pin line, such as "example.com/lib to 0123456789ab".
	Pinned  map[string]string
	Refused string
	Said    string
}

var (
	pushedLine  = regexp.MustCompile(`^(\S+): (?:pinned (.+), then )?pushed \S+$`)
	refusedLine = regexp.MustCompile(`^(\S+): pushing \S+ failed$`)
)

// Push runs worktree forest push on the root: each Go member pinned to the
// branch heads of the siblings it requires, then every branch pushed,
// libraries first. A refused push answers what was pushed before it, and an error.
func (r *Root) Push(ctx context.Context) (Pushed, error) {
	out, err := runWorktree(ctx, "", nil, "forest", "push", r.Path)
	pushed := Pushed{Pinned: map[string]string{}}
	saying := false
	var said []string
	for _, line := range lines(out.stderr) {
		glyph, text := marked(line)
		switch {
		case glyph == "✓" && pushedLine.MatchString(text):
			found := pushedLine.FindStringSubmatch(text)
			pushed.Members = append(pushed.Members, found[1])
			if found[2] != "" {
				pushed.Pinned[found[1]] = found[2]
			}
		case glyph == "✗" && refusedLine.MatchString(text):
			pushed.Refused, saying = refusedLine.FindStringSubmatch(text)[1], true
		case glyph == "" && saying:
			said = append(said, text)
		case glyph != "":
			saying = false
		}
	}
	pushed.Said = strings.Join(said, "\n")
	return pushed, err
}

// Landed is what worktree forest land did: each member it landed, with the
// commit it printed, and the members already on their default branch.
type Landed struct {
	Commits map[string]string
	Already []string
}

var (
	landedLine  = regexp.MustCompile(`^(\S+): landed \d+ commit\(s\) on \S+, (?:merged as|at) ([0-9a-f]+)$`)
	alreadyLine = regexp.MustCompile(`^(\S+): already on \S+$`)
)

// Land runs worktree forest land in the root: each member landed on its
// default branch in require order, and the forest removed once the last has.
func (r *Root) Land(ctx context.Context) (Landed, error) {
	out, err := runWorktree(ctx, r.Path, nil, "forest", "land")
	landed := Landed{Commits: map[string]string{}}
	for _, line := range lines(out.stderr) {
		_, text := marked(line)
		if found := landedLine.FindStringSubmatch(text); found != nil {
			landed.Commits[found[1]] = found[2]
		} else if found := alreadyLine.FindStringSubmatch(text); found != nil {
			landed.Already = append(landed.Already, found[1])
		}
	}
	return landed, err
}

// ranWorktree is what one run of worktree printed.
type ranWorktree struct {
	stdout, stderr string
}

// runWorktree runs dotfiles' worktree in dir, or here where dir is empty. A
// run that exits nonzero answers an error carrying what it printed on stderr.
func runWorktree(ctx context.Context, dir string, stdin io.Reader, args ...string) (ranWorktree, error) {
	var stdout, stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, "worktree", args...)
	cmd.Dir, cmd.Stdin, cmd.Stdout, cmd.Stderr = dir, stdin, &stdout, &stderr
	cmd.WaitDelay = time.Second
	// worktree colors a terminal, and a pipe reads plain text unless FORCE_COLOR says otherwise.
	cmd.Env = append(os.Environ(), "NO_COLOR=1")
	err := cmd.Run()
	out := ranWorktree{stdout: stdout.String(), stderr: stderr.String()}
	if errors.Is(err, exec.ErrNotFound) {
		return out, errors.New("worktree is not on PATH; dotfiles installs it, and every forest verb runs it")
	}
	if err != nil {
		return out, &WorktreeError{Args: args, Said: strings.TrimRight(out.stderr, "\n"), err: err}
	}
	return out, nil
}

// WorktreeError is a worktree run that exited nonzero, with what it said.
type WorktreeError struct {
	Args []string
	Said string
	err  error
}

func (e *WorktreeError) Error() string {
	return fmt.Sprintf("worktree %s: %v\n%s", strings.Join(e.Args, " "), e.err, e.Said)
}

func (e *WorktreeError) Unwrap() error { return e.err }

// marked splits a line worktree prints into its glyph and its text, the
// glyph empty for a line that continues the one above.
func marked(line string) (glyph, text string) {
	trimmed := strings.TrimLeft(line, " ")
	for _, mark := range []string{"✓", "✗", "▲", "●"} {
		if rest, ok := strings.CutPrefix(trimmed, mark+" "); ok {
			return mark, rest
		}
	}
	return "", strings.TrimRight(line, " ")
}

func lines(text string) []string {
	var kept []string
	for _, line := range strings.Split(text, "\n") {
		if line = strings.TrimSpace(line); line != "" {
			kept = append(kept, line)
		}
	}
	return kept
}

func lastLine(text string) string {
	kept := lines(text)
	if len(kept) == 0 {
		return ""
	}
	return kept[len(kept)-1]
}
