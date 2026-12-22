package cli

import (
	"fmt"
	"slices"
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
			"for each record or worklog it changed, where SLATE_EXPORT_RESOURCE_CHANGED_LOGS is\n" +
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
			"printed as unknown. A store keyed on the event's source and id holds an event\n" +
			"sent twice once. A run names any number of ids. It sends them in requests of\n" +
			"at most " + fmt.Sprint(changesExportRequestMax) + ", the API's cap, and prints the answers as one.\n" +
			"\n" +
			"It fails where the deployment exports no records, and where the collector\n" +
			"refused them or did not answer in time, so a caller keeps its place and asks\n" +
			"again. The requests before a failed one were sent.\n" +
			"\n" +
			"--json prints the keys\n" +
			"  " + jsonKeys(exported),
		Example:     "  slate changes export 3.81244/records/412 3.81250/worklogs/77 --json",
		Args:        cobra.MinimumNArgs(1),
		Annotations: scopesForService(scopeChangesExport),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			answer := api.ChangesExported{Sent: []string{}, Unknown: []string{}}
			for batch := range slices.Chunk(distinct(args), changesExportRequestMax) {
				exported, err := client.ExportChanges(cmd.Context(), batch)
				if err != nil {
					return handleAPIError(err)
				}
				answer.Sent = append(answer.Sent, exported.Sent...)
				answer.Unknown = append(answer.Unknown, exported.Unknown...)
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

// changesExportRequestMax is the most ids one POST /changes/export takes: maxItems on
// ChangesExport.ids in openapi.json, which slate's FEED_PAGE sets.
// TestChangesExportRequestMaxIsTheAPIsCap holds the two level.
const changesExportRequestMax = 1000

// distinct is ids in their first order with each repeat dropped, so a repeat in two requests is sent once.
func distinct(ids []string) []string {
	seen := make(map[string]bool, len(ids))
	kept := make([]string, 0, len(ids))
	for _, id := range ids {
		if !seen[id] {
			seen[id] = true
			kept = append(kept, id)
		}
	}
	return kept
}
