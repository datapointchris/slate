package cli

import (
	"context"
	"crypto/x509"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"slices"
	"strings"
	"syscall"
	"testing"

	"github.com/datapointchris/goselfupdate/autoupdate"
	"github.com/datapointchris/slate/cli/internal/transport"
	"github.com/spf13/cobra"
	"golang.org/x/oauth2"
)

func TestExitCodeFor(t *testing.T) {
	cases := []struct {
		name string
		err  error
		want int
	}{
		{"exitCode carries its own value", exitCode(1), 1},
		{"generic runtime error is 1", errors.New("boom"), 1},
		{"a refused connection is no answer", fmt.Errorf("reach the slate API at x: %w", &url.Error{Op: "Get", URL: "x", Err: &net.OpError{Op: "dial", Err: syscall.ECONNREFUSED}}), statusNoAnswer},
		{"a reset is no answer", &url.Error{Op: "Get", URL: "x", Err: &net.OpError{Op: "read", Err: syscall.ECONNRESET}}, statusNoAnswer},
		{"a refused certificate fails the same way on a rerun", &url.Error{Op: "Get", URL: "x", Err: x509.UnknownAuthorityError{}}, 1},
		{"a 503 is no answer", &transport.APIError{StatusCode: http.StatusServiceUnavailable}, statusNoAnswer},
		{"a 429 is no answer", &transport.APIError{StatusCode: http.StatusTooManyRequests}, statusNoAnswer},
		{"a login server's 503 is no answer", fmt.Errorf("obtain a token: %w", &oauth2.RetrieveError{Response: &http.Response{StatusCode: http.StatusServiceUnavailable}}), statusNoAnswer},
		{"a 401 needs a person", handleAPIError(&transport.APIError{StatusCode: http.StatusUnauthorized}), statusCredentialRefused},
		{"no login needs a person", handleAPIError(errNeedsLogin), statusCredentialRefused},
		{"a 409 the API explained is a refusal", handleAPIError(&transport.APIError{StatusCode: http.StatusConflict, Message: "no"}), 1},
		{"a 404 is a refusal", &transport.APIError{StatusCode: http.StatusNotFound}, 1},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := exitCodeFor(c.err); got != c.want {
				t.Errorf("exitCodeFor(%v) = %d, want %d", c.err, got, c.want)
			}
		})
	}
}

// A write whose connection drops after it left may have landed, so its rerun is
// no safe retry and it exits 1 rather than 4.
func TestAWriteThatLostItsAnswerExits1(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		if conn, _, err := w.(http.Hijacker).Hijack(); err == nil {
			_ = conn.Close()
		}
	}))
	defer server.Close()
	err := transport.New(server.URL, server.Client()).Send(context.Background(), http.MethodPost, "/issues", map[string]string{}, nil)
	var unknown *transport.OutcomeUnknownError
	if !errors.As(err, &unknown) || exitCodeFor(err) != 1 {
		t.Errorf("a POST whose connection dropped = %v, exit %d; want an unknown outcome, exit 1", err, exitCodeFor(err))
	}
}

// runLine drives the real tree through run, the path the shipped binary takes,
// with the version check suppressed. goclikit.Execute resolves the command
// from os.Args, so the line goes there rather than through SetArgs.
func runLine(t *testing.T, args ...string) error {
	t.Helper()
	original := os.Args
	os.Args = append([]string{"slate"}, args...)
	t.Cleanup(func() { os.Args = original })

	root := NewRootCommand()
	root.SetOut(io.Discard)
	root.SetErr(io.Discard)
	return run(root, autoupdate.Config{Suppress: true})
}

// A word a subcommand's SuggestFor lists is answered with that subcommand, at
// the root and inside a group alike.
func TestAWordASubcommandSuggestsForNamesThatSubcommand(t *testing.T) {
	for _, c := range []struct {
		args  []string
		meant string
	}{
		{[]string{"items", "show", "848"}, "issues"},
		{[]string{"view", "848", "--json"}, "show"},
		{[]string{"issues", "update", "1"}, "edit"},
	} {
		err := runLine(t, c.args...)
		if err == nil || !slices.Contains(strings.Fields(err.Error()), c.meant) {
			t.Errorf("%v answered %v, want it to name %q", c.args, err, c.meant)
		}
	}
}

// A flag the leaf would have taken, typed after a word naming no subcommand,
// leaves the word as the mistake at every depth.
func TestAFlagAfterAnUnknownWordRefusesTheWord(t *testing.T) {
	for _, args := range [][]string{
		{"bogus", "search", "foo", "--json"},
		{"issues", "bogus", "--json"},
		{"initiatives", "bogus", "5", "--json"},
		{"labels", "bogus", "--json"},
	} {
		if got := exitCodeFor(runLine(t, args...)); got != 2 {
			t.Errorf("%v exit = %d, want 2", args, got)
		}
	}
}

// cobra answers --help before it parses anything else, so a mistyped word
// asking for help would print the group's screen and exit 0 as though the word
// had been a subcommand.
func TestAWordTypedWithHelpIsRefusedAtEveryGroup(t *testing.T) {
	for _, args := range [][]string{
		{"issues", "bogus", "--help"},
		{"initiatives", "bogus", "--help"},
		{"labels", "bogus", "-h"},
	} {
		if got := exitCodeFor(runLine(t, args...)); got != 2 {
			t.Errorf("%v exit = %d, want 2", args, got)
		}
	}
}

// pflag keeps the last of two values, so a repeated single-value flag would
// drop the first without a word.
func TestASingleValueFlagGivenTwiceIsAUsageError(t *testing.T) {
	for _, c := range []struct {
		args  []string
		first string
	}{
		{[]string{"issues", "edit", "1", "--title", "Retry once", "--title", "Retry twice"}, `"Retry once" came first`},
		{[]string{"issues", "list", "--limit", "5", "-n", "6"}, `"5" came first`},
	} {
		err := runLine(t, c.args...)
		if exitCodeFor(err) != 2 || !strings.Contains(err.Error(), c.first) {
			t.Errorf("%v answered %v, want exit 2 naming %s", c.args, err, c.first)
		}
	}
}

// runTree drives the real tree through run, as runLine does, and returns the
// exit code Execute would.
func runTree(t *testing.T, args ...string) int {
	t.Helper()
	return exitCodeFor(runLine(t, args...))
}

func TestCommandTree_ExitCodes(t *testing.T) {
	cases := []struct {
		name string
		args []string
		want int
	}{
		{"bare root shows help (success)", nil, 0},
		{"bare auth shows help (success)", []string{"auth"}, 0},
		{"bare issues shows help (success)", []string{"issues"}, 0},
		{"unknown top-level command is usage error", []string{"nope"}, 2},
		{"unknown auth subcommand is usage error", []string{"auth", "nope"}, 2},
		{"unknown issues subcommand is usage error", []string{"issues", "nope"}, 2},
		{"unknown flag is usage error", []string{"--nonsense"}, 2},
		{"auth login rejects a second positional arg", []string{"auth", "login", "https://a.example", "extra"}, 2},
		{"issues show without a number is usage error", []string{"issues", "show"}, 2},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := runTree(t, c.args...); got != c.want {
				t.Errorf("args %v exit = %d, want %d", c.args, got, c.want)
			}
		})
	}
}

// No help passes a file's text through $(cat ...), which a command guard can
// refuse. Each text flag's -file twin is the form help shows instead.
func TestNoHelpCatsAFile(t *testing.T) {
	var walk func(*cobra.Command)
	walk = func(cmd *cobra.Command) {
		if strings.Contains(cmd.Example, "$(cat ") || strings.Contains(cmd.Long, "$(cat ") {
			t.Errorf("%s's help passes a file's text through $(cat ...)", cmd.CommandPath())
		}
		for _, child := range cmd.Commands() {
			walk(child)
		}
	}
	walk(NewRootCommand())
}
