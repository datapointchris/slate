package cli

import (
	"fmt"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"
)

// textFlags are the flags that carry markdown, so each one has a file twin
// wherever a command takes it.
var textFlags = []string{"description", "acceptance", "body", "evidence"}

// withTextFiles gives each named flag a --<flag>-file twin. The twin reads the
// text from a file, or from stdin as -, and sets the flag before RunE runs, so
// RunE reads the flag as though the text had been typed.
func withTextFiles(cmd *cobra.Command, flags ...string) *cobra.Command {
	for _, flag := range flags {
		cmd.Flags().String(flag+"-file", "", fmt.Sprintf("File holding --%s, or - for stdin", flag))
	}
	preRun := cmd.PreRunE
	cmd.PreRunE = func(cmd *cobra.Command, args []string) error {
		for _, flag := range flags {
			if err := readTextFile(cmd, flag); err != nil {
				return err
			}
		}
		if preRun != nil {
			return preRun(cmd, args)
		}
		return nil
	}
	return cmd
}

// readTextFile sets --<flag> from the file --<flag>-file names. Trailing line
// breaks are dropped, as "$(cat file)" drops them, so a blank file passes the
// empty value that --<flag> "" would.
func readTextFile(cmd *cobra.Command, flag string) error {
	f := cmd.Flags()
	file := flag + "-file"
	if !f.Changed(file) {
		return nil
	}
	if f.Changed(flag) {
		return goclikit.UsageError(fmt.Errorf("pass --%s or --%s, not both", flag, file))
	}
	text, err := readBodyFlag(cmd, file, f.Lookup(file).Value.String())
	if err != nil {
		return err
	}
	return f.Set(flag, strings.TrimRight(text, "\r\n"))
}
