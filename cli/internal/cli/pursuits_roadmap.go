package cli

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
	"text/tabwriter"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gotermstyle"
	"github.com/spf13/cobra"
	"gopkg.in/yaml.v3"

	"github.com/datapointchris/slate/cli/internal/api"
)

// roadmapFile is what `slate pursuits roadmap set --file` reads: the phases in the order they run.
// Phases is a pointer, so a file with no phases key reads apart from one that clears the roadmap.
type roadmapFile struct {
	Phases *[]api.RoadmapPhaseInput `yaml:"phases"`
}

func newPursuitsRoadmapCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "roadmap",
		Short: "Order a pursuit's ideas, initiatives and free issues in phases, each ended by a condition",
		Long: "A pursuit's roadmap orders some of its members in phases that run in order. Each\n" +
			"phase names the condition that ends it, in words, and closes once every record in\n" +
			"it closes. The current phase is the lowest one holding an open record. A record\n" +
			"sits in at most one roadmap, and an issue in an initiative moves with its\n" +
			"initiative, so name the initiative.",
		Example: "  slate pursuits roadmap show 2985\n" +
			"  slate pursuits roadmap set 2985 --file roadmap-2985.yaml --version 3",
	})
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading, newPursuitsRoadmapShowCommand())...)
	cmd.AddCommand(inGroup(groupChanging, newPursuitsRoadmapSetCommand())...)
	return cmd
}

func newPursuitsRoadmapShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "show <pursuit>",
		Short: "Show a pursuit's roadmap alone, with its version",
		Long: "Each phase prints in order with the condition that ends it, and each record in it\n" +
			"with its kind, its status, its furthest checked step and who holds it. --json\n" +
			"prints the roadmap as pursuit-roadmap.schema.json describes it, version included.",
		Example:     "  slate pursuits roadmap show \"Homelab on k3s\"\n  slate pursuits roadmap show 2985 --json | jq .version",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				roadmap, err := client.GetPursuitRoadmap(cmd.Context(), args[0])
				if err != nil {
					return handleArgumentAPIError(err)
				}
				return encodeJSON(cmd.OutOrStdout(), roadmap)
			}
			pursuit, err := client.GetPursuit(cmd.Context(), args[0], nil)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			shown := api.Project[api.Pursuit](pursuit)
			out := cmd.OutOrStdout()
			p := gotermstyle.PaletteFor(out)
			_, _ = fmt.Fprintf(out, "%s  %s\n", p.Cyan("#"+strconv.Itoa(shown.Number)), p.Bold(shown.Name))
			printRoadmap(out, shown)
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the roadmap with its version as JSON to stdout")
	return cmd
}

func newPursuitsRoadmapSetCommand() *cobra.Command {
	var (
		path    string
		version int
		asJSON  bool
	)
	cmd := &cobra.Command{
		Use:   "set <pursuit> --file <yaml> --version <version>",
		Short: "Apply a pursuit's whole roadmap in place of the version read",
		Long: "The file holds phases: a list of {ends_when, records}, in the order the phases\n" +
			"run, each record by number. The set replaces the whole roadmap, as Kubernetes\n" +
			"applies a manifest, and phases: [] clears it. A file with no phases key, an\n" +
			"empty one included, is refused. --version names the version read with\n" +
			"`slate pursuits roadmap show`, and a roadmap that moved since answers 409, unless\n" +
			"it already reads as the file asks. A record another roadmap holds answers 409\n" +
			"naming that pursuit. A record not yet in the pursuit joins it, a record left out\n" +
			"stays in it outside the roadmap, and each issue and initiative newly in the\n" +
			"roadmap is marked to be checked next. --file - reads the file from stdin.",
		Example: "  slate pursuits roadmap set 2985 --file roadmap-2985.yaml --version 3\n" +
			"  # roadmap-2985.yaml\n" +
			"  phases:\n" +
			"    - ends_when: every CI job runs on one identical node shape\n" +
			"      records: [6066, 6150]\n" +
			"    - ends_when: every app deploys one way, through Flux\n" +
			"      records: [3354, 6071]",
		Args:        cobra.ExactArgs(1),
		Annotations: personOnly(),
		RunE: func(cmd *cobra.Command, args []string) error {
			if path == "" {
				return goclikit.UsageError(errors.New("--file is required — the roadmap to apply, or - for stdin"))
			}
			if !cmd.Flags().Changed("version") {
				return goclikit.UsageError(errors.New("--version is required — the version `slate pursuits roadmap show` printed, 0 for a pursuit with none yet"))
			}
			body, err := readBodyFlag(cmd, "file", path)
			if err != nil {
				return err
			}
			phases, err := readRoadmapFile(body)
			if err != nil {
				return goclikit.UsageError(fmt.Errorf("--file %s: %w", path, err))
			}
			in := api.PursuitRoadmapInput{Version: version, Phases: phases}
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if asJSON {
				return printWrittenResource(cmd, func(ctx context.Context) error {
					_, err := client.SetPursuitRoadmap(ctx, args[0], in)
					return err
				})
			}
			written, err := client.SetPursuitRoadmap(cmd.Context(), args[0], in)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			roadmap := written.Pursuit.Roadmap
			summary := fmt.Sprintf("Set the roadmap of pursuit #%d %q to version %d: %d %s, %d %s.",
				written.Pursuit.Number, written.Pursuit.Name, roadmap.Version,
				len(roadmap.Phases), plural(len(roadmap.Phases), "phase", "phases"),
				roadmapRecordCount(roadmap), plural(roadmapRecordCount(roadmap), "record", "records"))
			return reportWrite(cmd, false, written, api.Effects(written.SideEffects, written.Warnings), summary)
		},
	}
	cmd.Flags().StringVar(&path, "file", "", "The roadmap file, YAML or JSON, or - for stdin (required)")
	cmd.Flags().IntVar(&version, "version", 0, "The roadmap `version` this set replaces, as roadmap show printed it (required)")
	cmd.Flags().BoolVar(&asJSON, "json", false, writtenResourceJSONHelp)
	return cmd
}

// readRoadmapFile reads a roadmap file's phases, refusing a key it does not know and a file with no
// phases key. A misspelled key or a producer that printed nothing then fails here, rather than
// reaching the API as a set that clears the roadmap.
func readRoadmapFile(body string) ([]api.RoadmapPhaseInput, error) {
	decoder := yaml.NewDecoder(bytes.NewBufferString(body))
	decoder.KnownFields(true)
	var file roadmapFile
	if err := decoder.Decode(&file); err != nil && !errors.Is(err, io.EOF) {
		return nil, err
	}
	if file.Phases == nil {
		return nil, errors.New("the file holds no phases key; phases: [] clears the roadmap")
	}
	return *file.Phases, nil
}

func roadmapRecordCount(roadmap api.PursuitRoadmap) int {
	count := 0
	for _, phase := range roadmap.Phases {
		count += len(phase.Records)
	}
	return count
}

// printRoadmap prints a pursuit's roadmap on its `roadmap:` line, then each phase in order with
// each record in it.
func printRoadmap(out io.Writer, pursuit api.Pursuit) {
	roadmap := pursuit.Roadmap
	_, _ = fmt.Fprintf(out, "  %-13s %s\n", "roadmap:", roadmapHeadline(pursuit))
	if len(roadmap.Phases) == 0 {
		return
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	for _, phase := range roadmap.Phases {
		_, _ = fmt.Fprintf(tw, "    phase %d — %s%s\n", phase.Position, phase.EndsWhen, phaseMark(roadmap, phase))
		for _, record := range phase.Records {
			held := ""
			if record.HeldBy != nil {
				held = "held by " + shortHolder(*record.HeldBy)
			}
			_, _ = fmt.Fprintf(tw, "      #%d\t%s\t%s\t%s\t%s\n", record.Number, record.Kind, roadmapRecordState(record), held, record.Title)
		}
	}
	_ = tw.Flush()
}

// roadmapHeadline is the roadmap's version and where it stands: the current phase and the condition
// that ends it, every phase closed beside whether the measure holds, or none and the command that
// writes one.
func roadmapHeadline(pursuit api.Pursuit) string {
	roadmap := pursuit.Roadmap
	if len(roadmap.Phases) == 0 {
		return fmt.Sprintf("none — `slate pursuits roadmap set %d --file <yaml> --version %d` writes one", pursuit.Number, roadmap.Version)
	}
	if current := roadmap.CurrentPhase; current != nil {
		for _, phase := range roadmap.Phases {
			if phase.Position == *current {
				return fmt.Sprintf("version %d, phase %d of %d — %s", roadmap.Version, *current, len(roadmap.Phases), phase.EndsWhen)
			}
		}
	}
	return fmt.Sprintf("version %d, every phase closed — %s", roadmap.Version, measureHolds(pursuit))
}

// measureHolds says whether a pursuit whose phases have all closed holds its measure, as the
// roadmap's measure_holds reads it.
func measureHolds(pursuit api.Pursuit) string {
	holds := pursuit.Roadmap.MeasureHolds
	switch {
	case holds == nil:
		return "nothing measures it"
	case *holds:
		return "measure holds: yes, so the pursuit completed"
	}
	return "measure holds: no, the pursuit is " + pursuit.Status
}

func phaseMark(roadmap api.PursuitRoadmap, phase api.RoadmapPhase) string {
	switch {
	case roadmap.CurrentPhase != nil && *roadmap.CurrentPhase == phase.Position:
		return "  (current)"
	case phase.IsClosed:
		return "  (closed)"
	}
	return ""
}

// roadmapRecordState is a record's status and its furthest checked step, as `active, build`.
func roadmapRecordState(record api.RoadmapRecord) string {
	var parts []string
	if status := strValue(record.Status); status != "" {
		parts = append(parts, status)
	}
	if record.Stage != nil {
		parts = append(parts, string(*record.Stage))
	}
	if len(parts) == 0 {
		return "-"
	}
	return strings.Join(parts, ", ")
}
