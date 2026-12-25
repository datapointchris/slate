package cli

import (
	"fmt"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/goclikit/timewindow"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// addWindowFlags registers --since and --until on a read bounded by time.
// rows names what the window narrows, as a plural phrase the help completes
// with "at or after this".
func addWindowFlags(cmd *cobra.Command, rows string) {
	cmd.Flags().String("since", "", fmt.Sprintf("Only %s at or after this: %s", rows, timewindow.Forms))
	cmd.Flags().String("until", "", fmt.Sprintf("Only %s before this; a day includes all of it", rows))
}

// readWindow resolves --since and --until to the API's window. A day
// is read in this machine's zone.
func readWindow(cmd *cobra.Command) (api.Window, error) {
	since, _ := cmd.Flags().GetString("since")
	until, _ := cmd.Flags().GetString("until")
	window, err := timewindow.Parse(since, until, time.Now())
	if err != nil {
		return api.Window{}, goclikit.UsageError(err)
	}
	return api.Window{Since: window.Since, Until: window.Until}, nil
}
