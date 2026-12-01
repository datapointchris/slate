package cli

import (
	_ "embed"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"text/tabwriter"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

// A weights command meets a 404 where the API predates the weights routes.
var weightsHints = []string{
	"See which API slate is pointed at: slate auth status",
	"Print the shape a weights file matches: slate weights schema",
}

// weightsFileSchema is the shape a weights file matches, which `slate weights schema` prints.
//
//go:embed weights.schema.json
var weightsFileSchema []byte

func newWeightsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "weights",
		Short: "Apply the weights a deployment counts cost in and scores each slot by, and read every file applied",
		Long: "A weights file declares the unit every cost and benefit counts in, each reported\n" +
			"kind's weight into one cost, and each score factor's weight. A slot's score is\n" +
			"benefit per week over the cost left, as a payback rate, with focus and age, each\n" +
			"a weighted log2 factor. `slate show` prints each factor with its weight.\n" +
			"\n" +
			"Each file applied becomes a row, and the newest is in force. Every earlier row\n" +
			"stays. With none applied, slate counts in unit `units` with one kind at weight 1.\n" +
			"slate stores the sha256 of the file's bytes, so a job keeping the file compares\n" +
			"it with `slate weights show --json` and applies the file only where they differ.\n" +
			"Applying a file changes no placement. The next upkeep finish places each slot\n" +
			"whose score moved past the file's replace_threshold.",
		Example: "  slate weights show\n" +
			"  slate weights set --file slate-weights.yaml\n" +
			"  slate weights list\n" +
			"  slate weights schema > weights.schema.json",
	})
	goclikit.WithRecoveryHints(cmd, weightsHints...)
	splitReadingFromChanging(cmd)
	// schema reads no API, so --api goes on each command that does rather than on the namespace.
	cmd.AddCommand(inGroup(groupReading,
		withAPIFlag(newWeightsShowCommand()),
		withAPIFlag(newWeightsListCommand()),
		newWeightsSchemaCommand(),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		withAPIFlag(newWeightsSetCommand()),
	)...)
	return cmd
}

func newWeightsShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "show",
		Short: "Show the weights in force: the unit, the basis, the digest, and each kind's and factor's weight",
		Long: "--json prints the shape weights-show.schema.json in slate's cli/internal/cli\n" +
			"describes. Its digest is the sha256 of the applied file's bytes, as sha256sum\n" +
			"prints it, and null on slate's defaults.",
		Example:     "  slate weights show\n  slate weights show --json | jq -r .digest",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			weights, err := client.GetWeights(cmd.Context())
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), weights)
			}
			printWeights(cmd.OutOrStdout(), weights)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the weights in force as JSON to stdout")
	return cmd
}

func newWeightsListCommand() *cobra.Command {
	var (
		asJSON bool
		limit  int
	)
	cmd := &cobra.Command{
		Use:         "list",
		Short:       "List every weights file applied, the newest first",
		Long:        "The first row is the one in force. slate's defaults are no row, so they are never listed.",
		Example:     "  slate weights list\n  slate weights list --limit 3 --json",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			rows, err := client.ListWeights(cmd.Context(), limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), rows)
			}
			printWeightsList(cmd.OutOrStdout(), rows)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output every applied row as JSON to stdout")
	addLimitFlag(cmd, &limit)
	return cmd
}

func newWeightsSchemaCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "schema",
		Short: "Print the JSON Schema a weights file matches",
		Long: "A weights file is YAML or JSON. Check one against this schema before applying\n" +
			"it, such as in the CI of the repo that keeps it. The API checks the same shape\n" +
			"and refuses a file that does not match, naming each field it refused.",
		Example: "  slate weights schema > weights.schema.json",
		Args:    cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			_, err := cmd.OutOrStdout().Write(weightsFileSchema)
			return err
		},
	}
}

func newWeightsSetCommand() *cobra.Command {
	var (
		path   string
		asJSON bool
	)
	cmd := &cobra.Command{
		Use:   "set --file <path>",
		Short: "Apply a weights file as the weights in force, keeping every earlier one",
		Long: "Sends the file's bytes as they are, so the digest slate stores equals sha256sum\n" +
			"of the file. A file whose digest matches the weights in force writes nothing and\n" +
			"warns. A file moving the cost unit warns too, because each benefit already judged\n" +
			"counts in the unit it was judged in. `slate weights schema` prints the shape.",
		Example: "  slate weights set --file slate-weights.yaml\n" +
			"  slate weights set --file slate-weights.yaml --json | jq -r .weights.digest",
		Args:        cobra.NoArgs,
		Annotations: scopesForService(scopeWeightsWrite),
		RunE: func(cmd *cobra.Command, _ []string) error {
			if path == "" {
				return goclikit.UsageError(errors.New("--file is required — the weights file to apply"))
			}
			file, err := os.ReadFile(path)
			if err != nil {
				return goclikit.UsageError(fmt.Errorf("--file %s: %w", path, err))
			}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.SetWeights(cmd.Context(), string(file), issueZone())
			if err != nil {
				return handleArgumentAPIError(err)
			}
			weights := written.Weights
			summary := fmt.Sprintf("Weights %s in force: %s, digest %s.", weightsID(weights), weights.Unit, strValue(weights.Digest))
			return reportWrite(cmd, asJSON, written, written.WriteEffects, summary)
		},
	}
	cmd.Flags().StringVar(&path, "file", "", "The weights file to apply, YAML or JSON (required)")
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the weights in force, with the write's side effects and warnings, as JSON to stdout")
	return cmd
}

func weightsID(weights api.Weights) string {
	if weights.ID == nil {
		return "defaults"
	}
	return strconv.Itoa(*weights.ID)
}

func printWeights(out io.Writer, weights api.Weights) {
	if weights.Defaults {
		_, _ = fmt.Fprintln(out, "slate's defaults: no weights file applied")
	} else {
		applied := "-"
		if weights.AppliedTS != nil {
			applied = weights.AppliedTS.Local().Format("2006-01-02 15:04 MST")
		}
		_, _ = fmt.Fprintf(out, "Weights %s, applied %s by %s\n", weightsID(weights), applied, strValue(weights.AppliedBy))
	}
	field := func(label, value string) {
		_, _ = fmt.Fprintf(out, "  %-8s %s\n", label+":", value)
	}
	field("unit", weights.Unit)
	field("basis", weights.Basis)
	field("digest", orDash(strValue(weights.Digest)))
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "\n  KIND\tWEIGHT")
	kinds := make([]string, 0, len(weights.Kinds))
	for kind := range weights.Kinds {
		kinds = append(kinds, kind)
	}
	slices.Sort(kinds)
	for _, kind := range kinds {
		_, _ = fmt.Fprintf(tw, "  %s\t%g\n", kind, weights.Kinds[kind])
	}
	_, _ = fmt.Fprintln(tw, "\n  SCORE FACTOR\tWEIGHT")
	_, _ = fmt.Fprintf(tw, "  delay_cost_over_cost\t%g\n", weights.Score.DelayCostOverCost)
	_, _ = fmt.Fprintf(tw, "  focus\t%g\n", weights.Score.Focus)
	_, _ = fmt.Fprintf(tw, "  age\t%g\n", weights.Score.Age)
	_, _ = fmt.Fprintf(tw, "  replace_threshold\t%g\n", weights.Score.ReplaceThreshold)
	_ = tw.Flush()
}

func printWeightsList(out io.Writer, rows []api.Weights) {
	if len(rows) == 0 {
		_, _ = fmt.Fprintln(out, "No weights file applied; slate's defaults are in force.")
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "ID\tAPPLIED\tBY\tUNIT\tDIGEST\tKINDS")
	for _, row := range rows {
		applied, digest := "-", strValue(row.Digest)
		if row.AppliedTS != nil {
			applied = row.AppliedTS.Local().Format("2006-01-02 15:04 MST")
		}
		if len(digest) > 12 {
			digest = digest[:12]
		}
		_, _ = fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%d\n", weightsID(row), applied, strValue(row.AppliedBy), row.Unit, digest, len(row.Kinds))
	}
	_ = tw.Flush()
}
