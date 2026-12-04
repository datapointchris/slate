package cli

import (
	"context"
	"fmt"
	"time"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// newPinCommand pins a record of one kind. Every kind's pin reads the same, so
// each kind's command shares this one.
func newPinCommand(kind, closes, example string) *cobra.Command {
	var (
		session string
		asJSON  bool
	)
	cmd := &cobra.Command{
		Use:   "pin <" + kind + ">",
		Short: "Hold an " + kind + " at the top of `slate next`, above every score",
		Long: "A pin is the one way work goes ahead of its score. It stands until `unpin`,\n" +
			"or until the " + kind + " " + closes + ".\n" +
			"Whatever the pinned work waits on sorts just ahead of it. Pinned records sort\n" +
			"among themselves by score, then rank. Only a person reaches this, so an\n" +
			"automated order never pins its own favorite. A service holding\n" +
			"slate.pins.carry files an issue pinned for the person who chose it first, as\n" +
			"`issues create --pin-for` says, and pins nothing else.",
		Example:     example,
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			place := agentPlace(session)
			pin := api.PinInput{Session: place.Session, Host: place.Host}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, _, _, err := queuePlaceWrites[kind].pin(ctx, client, args[0], pin)
					return err
				})
			}
			written, effects, pinned, err := queuePlaceWrites[kind].pin(cmd.Context(), client, args[0], pin)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, effects, fmt.Sprintf("Pinned %s", pinned))
		},
	}
	addActingSessionFlag(cmd.Flags(), &session, agentSessionHelp)
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// newUnpinCommand unpins a record of one kind.
func newUnpinCommand(kind, example string) *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "unpin <" + kind + ">",
		Short:       "Drop an " + kind + "'s pin, so its score places it again",
		Example:     example,
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, _, _, err := queuePlaceWrites[kind].unpin(ctx, client, args[0])
					return err
				})
			}
			written, effects, unpinned, err := queuePlaceWrites[kind].unpin(cmd.Context(), client, args[0])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, false, written, effects, fmt.Sprintf("Unpinned %s", unpinned))
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

func newIssuesPinCommand() *cobra.Command {
	return newPinCommand("issue", "closes", "  slate issues pin 412")
}

func newIssuesUnpinCommand() *cobra.Command {
	return newUnpinCommand("issue", "  slate issues unpin 412")
}

func newInitiativesPinCommand() *cobra.Command {
	return newPinCommand("initiative", "finishes or is shelved", "  slate initiatives pin \"Ship the tracker\"")
}

func newInitiativesUnpinCommand() *cobra.Command {
	return newUnpinCommand("initiative", "  slate initiatives unpin \"Ship the tracker\"")
}

func newIdeasPinCommand() *cobra.Command {
	return newPinCommand("idea", "is promoted and that work closes or is shelved, since a promotion keeps the pin on the number", "  slate ideas pin 1530")
}

func newIdeasUnpinCommand() *cobra.Command {
	return newUnpinCommand("idea", "  slate ideas unpin 1530")
}

// withPin is a detail view's band, followed by the pin that holds the record
// ahead of it, and the ref that carried the pin where a service's filing did.
func withPin(band string, pinnedTS *time.Time, pinnedBy, pinnedVia *string) string {
	if pinnedTS == nil {
		return band
	}
	pin := fmt.Sprintf("%s — pinned ahead of every score by %s on %s", band, orDash(strValue(pinnedBy)), localDay(*pinnedTS))
	if pinnedVia != nil {
		pin += ", via " + *pinnedVia
	}
	return pin
}
