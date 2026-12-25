package cli

import (
	"fmt"
	"time"

	"github.com/datapointchris/goclikit/timewindow"
	"github.com/spf13/cobra"
)

// addChangedSinceFlag registers --since on a list whose reader keeps a copy
// and asks only for what moved. rows names what the list holds, as a plural.
// It registers no --until, because a row reads as it stands now.
func addChangedSinceFlag(cmd *cobra.Command, rows string) {
	cmd.Flags().String("since", "", fmt.Sprintf(
		"Only %s that read differently than they did at this time: %s", rows, timewindow.Forms))
}

// readChangedSince resolves --since to an instant, zero where it is unset.
func readChangedSince(cmd *cobra.Command) (time.Time, error) {
	window, err := readWindow(cmd)
	return window.Since, err
}
