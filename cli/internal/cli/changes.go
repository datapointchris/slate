package cli

import (
	"fmt"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

func newChangesCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "changes",
		Short: "Send change events to the log collector again",
		Long: "slate exports each committed write as slate.resource_changed log records, one\n" +
			"for each record or worklog it changed, where EXPORT_RESOURCE_CHANGED_LOGS is\n" +
			"true. An export that fails is lost, while the audit trail keeps the change.\n" +
			"`export` sends named events again, built by the same code as the commit's.\n" +
			"`slate show <collection> --since <cursor> --json` prints each event's id.",
		Example: "  slate changes export 3.81244/records/412 3.81250/worklogs/77",
	})
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupChanging, newChangesExportCommand())...)
	return cmd
}

func newChangesExportCommand() *cobra.Command {
	var asJSON bool
	exported := fetchedType((*api.Client).ExportChanges)
	cmd := &cobra.Command{
		Use:   "export <event id>...",
		Short: "Send the log collector each named slate.resource_changed event again",
		Long: "Each id is a CloudEvent id the change feed answered: <epoch>.<row id>/records/<number>\n" +
			"or <epoch>.<row id>/worklogs/<worklog id>. slate sends each event's record again,\n" +
			"as its commit's export built it, and answers once the collector took them all.\n" +
			"An id that names no event of the feed's current epoch is sent nothing and\n" +
			"printed as unknown. A warehouse keyed on the event id counts an event sent\n" +
			"twice once. One run names at most " + fmt.Sprint(changesExportMax) + " ids.\n" +
			"\n" +
			"It fails where the deployment exports no records, and where the collector\n" +
			"refused them, so a caller keeps its place and asks again.\n" +
			"\n" +
			"--json prints the keys\n" +
			"  " + jsonKeys(exported),
		Example:     "  slate changes export 3.81244/records/412 3.81250/worklogs/77 --json",
		Args:        cobra.RangeArgs(1, changesExportMax),
		Annotations: scopesForService(scopeChangesExport),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			answer, err := client.ExportChanges(cmd.Context(), args)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), answer)
			}
			out := cmd.OutOrStdout()
			_, _ = fmt.Fprintf(out, "Sent %d events to the log collector again.\n", len(answer.Sent))
			if len(answer.Unknown) > 0 {
				_, _ = fmt.Fprintf(out, "%d name no event of the feed's current epoch: %s\n", len(answer.Unknown), strings.Join(answer.Unknown, " "))
			}
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output what was sent and what is unknown as JSON to stdout")
	return cmd
}

// changesExportMax is the most ids one export names, as the API caps it.
const changesExportMax = 1000
