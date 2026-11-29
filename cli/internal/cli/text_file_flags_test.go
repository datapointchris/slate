package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/spf13/cobra"
)

// A twin sets its flag as typing the text would: the file's text, or stdin's
// under -, with trailing line breaks dropped. A blank file sets the flag empty,
// which is what clears a field on an edit.
func TestATextFileSetsItsFlagAsTypingTheTextWould(t *testing.T) {
	dir := t.TempDir()
	table := filepath.Join(dir, "table.md")
	blank := filepath.Join(dir, "blank.md")
	if err := os.WriteFile(table, []byte("| a | b |\n|---|---|\n\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(blank, []byte("\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name, file, stdin, want string
	}{
		{"a file", table, "", "| a | b |\n|---|---|"},
		{"stdin", "-", "it's \"quoted\" $HOME\n", "it's \"quoted\" $HOME"},
		{"a blank file", blank, "", ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			var body string
			changed := false
			cmd := &cobra.Command{RunE: func(cmd *cobra.Command, _ []string) error {
				changed = cmd.Flags().Changed("body")
				return nil
			}}
			cmd.Flags().StringVar(&body, "body", "", "")
			withTextFiles(cmd, "body")
			cmd.SetArgs([]string{"--body-file", c.file})
			cmd.SetIn(strings.NewReader(c.stdin))
			if err := cmd.Execute(); err != nil {
				t.Fatalf("run: %v", err)
			}
			if !changed || body != c.want {
				t.Errorf("--body = %q (set: %v), want %q set", body, changed, c.want)
			}
		})
	}
}

// Every command that takes a text flag takes its file twin too, and no help
// passes a file's text through $(cat ...), which a command guard can refuse.
func TestEveryTextFlagHasAFileTwinAndNoHelpCatsAFile(t *testing.T) {
	var walk func(*cobra.Command)
	walk = func(cmd *cobra.Command) {
		for _, flag := range textFlags {
			if cmd.LocalFlags().Lookup(flag) != nil && cmd.LocalFlags().Lookup(flag+"-file") == nil {
				t.Errorf("%s takes --%s but not --%s-file", cmd.CommandPath(), flag, flag)
			}
		}
		if strings.Contains(cmd.Example, "$(cat ") || strings.Contains(cmd.Long, "$(cat ") {
			t.Errorf("%s's help passes a file's text through $(cat ...)", cmd.CommandPath())
		}
		for _, child := range cmd.Commands() {
			walk(child)
		}
	}
	walk(NewRootCommand())
}
