package cli

import (
	"context"
	"fmt"
	"io"
	"strconv"
	"text/tabwriter"

	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

func newInitiativesSharedPathsCommand() *cobra.Command {
	var (
		pursuit string
		asJSON  bool
	)
	cmd := &cobra.Command{
		Use:   "shared-paths [--pursuit <pursuit>]",
		Short: "Show which active initiatives' open issues change the same paths",
		Long: "Prints each plan in a cut of the active initiatives, then each pair of them\n" +
			"whose open issues, ready or blocked, name a path in common. Two paths meet\n" +
			"where one equals the other or sits under it, either way round. The default\n" +
			"cut is every claimed active initiative, then the unclaimed ones next in the\n" +
			"queue's order. --pursuit cuts every active initiative of one pursuit instead,\n" +
			"so a someday initiative in it is never compared. --json prints the cut as\n" +
			"initiative-shared-paths.schema.json describes it, a pair sharing nothing left out.",
		Example: "  slate initiatives shared-paths\n" +
			"  slate initiatives shared-paths --pursuit \"Homelab on k3s\" --json | jq '.pairs'",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if selectsFields(cmd) {
				return printSelectedAnswer(cmd, func(ctx context.Context) error {
					_, err := client.GetSharedPaths(ctx, pursuit)
					return err
				})
			}
			read, err := client.GetSharedPaths(cmd.Context(), pursuit)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), read)
			}
			printSharedPaths(cmd.OutOrStdout(), read)
			return nil
		},
	}
	cmd.Flags().StringVar(&pursuit, "pursuit", "", "Cut the active initiatives of one pursuit, by `number or exact name`")
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the cut and each pair sharing a path as JSON to stdout")
	addFieldsFlag(cmd)
	return cmd
}

// printSharedPaths prints the cut on one line, each plan in it, then each pair with its paths.
func printSharedPaths(out io.Writer, read api.SharedPaths) {
	p := gotermstyle.PaletteFor(out)
	cut := "The default cut"
	switch {
	case read.Pursuit != nil:
		cut = fmt.Sprintf("Pursuit %s %s", p.Cyan("#"+strconv.Itoa(read.Pursuit.Number)), p.Bold(read.Pursuit.Name))
	case read.NextInOrder != nil:
		cut = fmt.Sprintf("The claimed plans, then the next %d in the order", *read.NextInOrder)
	}
	_, _ = fmt.Fprintf(out, "%s: %d %s, %d %s sharing paths.\n", cut,
		len(read.Plans), plural(len(read.Plans), "plan", "plans"), len(read.Pairs), plural(len(read.Pairs), "pair", "pairs"))
	if len(read.Plans) == 0 {
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "  PLAN\tISSUES\tPATHS\tHOLDER\tNAME")
	for _, plan := range read.Plans {
		holder := "-"
		if plan.Holder != nil {
			holder = shortHolder(*plan.Holder)
		}
		_, _ = fmt.Fprintf(tw, "  #%d\t%d\t%d\t%s\t%s\n", plan.Number, plan.IssuesNamingPaths, plan.Paths, holder, plan.Name)
	}
	_ = tw.Flush()
	for _, pair := range read.Pairs {
		pairing := api.Project[[2]int](pair.Initiatives)
		_, _ = fmt.Fprintf(out, "\n  #%d and #%d share %d %s:\n", pairing[0], pairing[1], len(pair.Paths), plural(len(pair.Paths), "path", "paths"))
		for _, path := range pair.Paths {
			_, _ = fmt.Fprintf(out, "    %s\n", path)
		}
	}
}
