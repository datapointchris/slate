package cli

import (
	"context"
	"errors"
	"fmt"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/spf13/cobra"
)

func newInitiativesFoldCommand() *cobra.Command {
	var (
		into   string
		holder string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "fold <initiative> --into <initiative>",
		Short: "Fold an initiative into another that covers its work, moving its issues and documents",
		Long: "Moves the initiative's issues and documents to the one --into names, with what\n" +
			"it waits on and what waits on it, and every other row on its number. Its number\n" +
			"then leads to the other, as an idea's fold leads.\n" +
			"\n" +
			"Under an upkeep pass, an initiative holding a pitch or a design document is\n" +
			"refused, because only a person folds a shaped initiative. `slate upkeep undo`\n" +
			"puts back a pass's fold: the initiative returns with its issues and documents.\n" +
			"Another holder's live claim on either refuses the fold. The --holder's claim\n" +
			"on the folded initiative moves to the other, and --holder defaults to you.",
		Example:     "  slate initiatives fold 31 --into 24",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeInitiativesFold),
		RunE: func(cmd *cobra.Command, args []string) error {
			if strings.TrimSpace(into) == "" {
				return goclikit.UsageError(errors.New("--into is required: the initiative that covers this one's work"))
			}
			var holderPtr *string
			if cmd.Flags().Changed("holder") {
				holderPtr = &holder
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.FoldInitiative(ctx, args[0], into, holderPtr)
					return err
				})
			}
			written, err := client.FoldInitiative(cmd.Context(), args[0], into, holderPtr)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			summary := fmt.Sprintf("Folded %s into #%d %s.", args[0], written.Initiative.Number, written.Initiative.Name)
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), summary)
		},
	}
	cmd.Flags().StringVar(&into, "into", "", "The initiative that covers this one's work, by number or name")
	cmd.Flags().StringVar(&holder, "holder", "", "Whose claim on the folded initiative moves with it; you where not given")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}
