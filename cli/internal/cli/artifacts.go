package cli

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
)

var artifactHints = []string{
	"List a record's artifacts: slate artifacts list <record>",
}

func newArtifactsCommand() *cobra.Command {
	cmd := goclikit.AsNamespace(&cobra.Command{
		Use:   "artifacts",
		Short: "Write and read a record's artifacts, files of any type kept a version at a time",
		Long: "A record of any kind keeps artifacts: files such as a page sketch, its HTML\n" +
			"source or a built screenshot. Each is named on its record, as 6649/home-page,\n" +
			"and every write adds a version holding the file's bytes, its media type and the\n" +
			"sha256 of its bytes. A version names who wrote it, the agent session that did,\n" +
			"and the worklog that session was in. --built-to names the version of another\n" +
			"artifact it was built to, as a screenshot names the page it shows.\n" +
			"\n" +
			"`list` and `show` read no bytes. `get` writes one version's bytes to a file.\n" +
			"`open` downloads a record's artifacts and opens them as one local page, each\n" +
			"build beside the version it was built to.",
		Example: "  slate artifacts write 6649 home-page --file home.png\n" +
			"  slate artifacts write 6649 home-shot --file shot.png --built-to 6649/home-html@2\n" +
			"  slate artifacts list 6649 --with-issues\n" +
			"  slate artifacts get 6649 home-page --out home.png\n" +
			"  slate artifacts open 6649 --with-issues",
	})
	goclikit.WithRecoveryHints(cmd, artifactHints...)
	splitReadingFromChanging(cmd)
	cmd.AddCommand(inGroup(groupReading,
		goclikit.WithRecoveryHints(newArtifactsListCommand(), artifactHints...),
		goclikit.WithRecoveryHints(newArtifactsShowCommand(), artifactHints...),
		goclikit.WithRecoveryHints(newArtifactsGetCommand(), artifactHints...),
		goclikit.WithRecoveryHints(newArtifactsOpenCommand(), artifactHints...),
	)...)
	cmd.AddCommand(inGroup(groupChanging,
		goclikit.WithRecoveryHints(newArtifactsWriteCommand(), artifactHints...),
	)...)
	return cmd
}

func newArtifactsWriteCommand() *cobra.Command {
	var (
		asJSON      bool
		file        string
		contentType string
		builtTo     string
		session     string
	)
	cmd := &cobra.Command{
		Use:   "write <record> <name>",
		Short: "Write an artifact's next version from a file, creating the artifact on its first",
		Long: "The file is read whole and sent as it is. Its media type is --content-type,\n" +
			"else the one its extension names, else the one its first bytes suggest. A\n" +
			"write whose bytes, type and --built-to all match the newest version's writes\n" +
			"nothing and warns. The API refuses a file past its cap with 413, naming it.\n" +
			"\n" +
			"--built-to is <record>/<name>, or <record>/<name>@<version>, and names the\n" +
			"newest version where it gives none. The API answers 422 where it names\n" +
			"nothing, and prints the version it resolved.\n" +
			"\n" +
			"The version is written as the login slate runs under, and names the session\n" +
			"and the worklog it is in.",
		Example: "  slate artifacts write 6649 home-page --file home.png\n" +
			"  slate artifacts write 6649 home-html --file home.html --content-type 'text/html; charset=utf-8'\n" +
			"  slate artifacts write 6649 home-shot --file shot.png --built-to 6649/home-html",
		Args:        cobra.ExactArgs(2),
		Annotations: scopesForService(scopeClaimedRecordArtifactsWrite),
		RunE: func(cmd *cobra.Command, args []string) error {
			content, err := os.ReadFile(file)
			if err != nil {
				return goclikit.UsageError(fmt.Errorf("read --file: %w", err))
			}
			if len(content) == 0 {
				return goclikit.UsageError(fmt.Errorf("--file %s is empty; an artifact version holds bytes", file))
			}
			place := agentPlace(session)
			in := api.ArtifactWriteInput{
				Content:     content,
				ContentType: artifactContentType(contentType, file, content),
				BuiltTo:     nonEmpty(builtTo),
				Session:     place.Session,
				Host:        place.Host,
			}
			client, err := newTransferClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			written, err := client.WriteArtifact(cmd.Context(), args[0], args[1], in)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			return reportWrite(cmd, asJSON, written, api.Effects(written.SideEffects, written.Warnings), artifactWriteSummary(written))
		},
	}
	f := cmd.Flags()
	f.StringVar(&file, "file", "", "The file holding the version's bytes")
	_ = cmd.MarkFlagRequired("file")
	f.StringVar(&contentType, "content-type", "", "The media type to store it as (default from the file's extension, else its bytes)")
	f.StringVar(&builtTo, "built-to", "", "The version it was built to, as <record>/<name>[@<version>]")
	addActingSessionFlag(f, &session, agentSessionHelp+", which wrote it")
	f.BoolVar(&asJSON, "json", false, writtenJSONHelp)
	return cmd
}

// artifactContentType is the media type a write sends: the one asked for, else the one the
// file's extension names, else the one its first bytes suggest.
func artifactContentType(asked, file string, content []byte) string {
	if asked != "" {
		return asked
	}
	if byExtension := mime.TypeByExtension(filepath.Ext(file)); byExtension != "" {
		return byExtension
	}
	return http.DetectContentType(content)
}

func artifactWriteSummary(written api.ArtifactWritten) string {
	artifact := written.Artifact
	if len(artifact.Versions) == 0 {
		return ""
	}
	newest := artifact.Versions[len(artifact.Versions)-1]
	for _, warning := range written.Warnings {
		if warning.Code == "artifact_unchanged" {
			return fmt.Sprintf("%s stays at version %d", artifact.Address, newest.Version)
		}
	}
	line := fmt.Sprintf("Wrote %s version %d, %s, %s, %s", artifact.Address, newest.Version, newest.ContentType,
		byteSize(newest.ByteCount), newest.ContentDigest)
	if built := strValue(newest.BuiltTo); built != "" {
		line += ", built to " + built
	}
	if worklog := strValue(newest.Worklog); worklog != "" {
		line += ", in worklog " + worklog
	}
	return line
}

func newArtifactsListCommand() *cobra.Command {
	var (
		asJSON     bool
		limit      int
		withIssues bool
	)
	cmd := &cobra.Command{
		Use:   "list <record>",
		Short: "List a record's artifacts with their newest version, and with --with-issues an initiative's issues' too",
		Long: "The record's own come first, then each issue's by its number, each record's by\n" +
			"name. --with-issues reads an initiative's issues, and the API refuses it on any\n" +
			"other kind. No bytes are read.",
		Example:     "  slate artifacts list 6649\n  slate artifacts list 6649 --with-issues --json",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			artifacts, err := client.ListArtifacts(cmd.Context(), args[0], withIssues, limitFlag(cmd))
			if err != nil {
				return handleArgumentAPIError(err)
			}
			switch {
			case asJSON:
				return encodeJSON(cmd.OutOrStdout(), artifacts)
			case len(artifacts) == 0:
				_, _ = fmt.Fprintln(cmd.OutOrStdout(), "No artifacts.")
			default:
				summaries := make([]api.ArtifactSummary, len(artifacts))
				for i, artifact := range artifacts {
					summaries[i] = api.Project[api.ArtifactSummary](artifact)
				}
				printArtifactsTable(cmd.OutOrStdout(), summaries, time.Now(), "")
			}
			return nil
		},
	}
	addLimitFlag(cmd, &limit)
	cmd.Flags().BoolVar(&withIssues, "with-issues", false, "With an initiative, its issues' artifacts too")
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the artifacts as JSON to stdout")
	return cmd
}

func printArtifactsTable(out io.Writer, artifacts []api.ArtifactSummary, now time.Time, prefix string) {
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, prefix+"ARTIFACT\tVERSION\tTYPE\tSIZE\tWRITTEN\tWORKLOG\tBUILT TO")
	for _, artifact := range artifacts {
		latest := artifact.Latest
		_, _ = fmt.Fprintf(tw, "%s%s\t%d\t%s\t%s\t%s\t%s\t%s\n", prefix, artifact.Address, latest.Version, latest.ContentType,
			byteSize(latest.ByteCount), localClock(latest.WrittenTS, now), orDash(strValue(latest.Worklog)), orDash(strValue(latest.BuiltTo)))
	}
	_ = tw.Flush()
}

func newArtifactsShowCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:         "show <record> <name>",
		Short:       "Show an artifact and every version, without their bytes",
		Long:        "Each version is listed oldest first, with its type, size, digest, what it was\nbuilt to, who wrote it and the worklog it was written in.",
		Example:     "  slate artifacts show 6649 home-page\n  slate artifacts show 6649 home-page --json",
		Args:        cobra.ExactArgs(2),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			artifact, err := client.GetArtifact(cmd.Context(), args[0], args[1])
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if asJSON {
				return encodeJSON(cmd.OutOrStdout(), artifact)
			}
			printArtifact(cmd.OutOrStdout(), artifact, time.Now())
			return nil
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Output the artifact as JSON to stdout")
	return cmd
}

func printArtifact(out io.Writer, artifact api.Artifact, now time.Time) {
	_, _ = fmt.Fprintf(out, "%s on #%d %s\n", artifact.Address, artifact.Record.Number, artifact.Record.Title)
	_, _ = fmt.Fprintf(out, "Started %s, %d versions\n\n", localClock(artifact.CreatedTS, now), len(artifact.Versions))
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	_, _ = fmt.Fprintln(tw, "VERSION\tTYPE\tSIZE\tDIGEST\tBUILT TO\tWRITTEN\tBY\tWORKLOG")
	for _, version := range artifact.Versions {
		_, _ = fmt.Fprintf(tw, "%d\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", version.Version, version.ContentType, byteSize(version.ByteCount),
			shortDigest(version.ContentDigest), orDash(strValue(version.BuiltTo)), localClock(version.WrittenTS, now), version.WrittenBy,
			orDash(strValue(version.Worklog)))
	}
	_ = tw.Flush()
}

func newArtifactsGetCommand() *cobra.Command {
	var (
		version int
		out     string
	)
	cmd := &cobra.Command{
		Use:   "get <record> <name> --out <path>",
		Short: "Write one version's bytes to a file, the newest unless --version names one",
		Long: "--out - writes the bytes to stdout. The bytes are checked against the digest the\n" +
			"API answered before the file is written, and the file is replaced whole, so a\n" +
			"read cut short never leaves part of one.",
		Example:     "  slate artifacts get 6649 home-page --out home.png\n  slate artifacts get 6649 home-page --version 1 --out - | file -",
		Args:        cobra.ExactArgs(2),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newTransferClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			if !cmd.Flags().Changed("version") {
				artifact, err := client.GetArtifact(cmd.Context(), args[0], args[1])
				if err != nil {
					return handleArgumentAPIError(err)
				}
				if len(artifact.Versions) == 0 {
					return fmt.Errorf("%s holds no version", artifact.Address)
				}
				version = artifact.Versions[len(artifact.Versions)-1].Version
			}
			content, err := readCheckedContent(cmd.Context(), client, args[0], args[1], version)
			if err != nil {
				return handleArgumentAPIError(err)
			}
			if out == "-" {
				_, err := cmd.OutOrStdout().Write(content.Bytes)
				return err
			}
			if err := replaceFile(out, content.Bytes); err != nil {
				return fmt.Errorf("write --out: %w", err)
			}
			_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "Wrote version %d of %s/%s, %s, %s, to %s\n", version, args[0], args[1],
				content.ContentType, byteSize(len(content.Bytes)), out)
			return nil
		},
	}
	cmd.Flags().IntVar(&version, "version", 0, "The version to get (default the newest)")
	cmd.Flags().StringVar(&out, "out", "", "The file to write the bytes to, or - for stdout")
	_ = cmd.MarkFlagRequired("out")
	return cmd
}

// readCheckedContent reads one version's bytes and refuses them where their sha256 is not the
// digest the API tagged them with.
func readCheckedContent(ctx context.Context, client *api.Client, record, name string, version int) (api.ArtifactContent, error) {
	content, err := client.GetArtifactContent(ctx, record, name, version)
	if err != nil {
		return api.ArtifactContent{}, err
	}
	if content.Digest != "" && content.Digest != sha256Digest(content.Bytes) {
		return api.ArtifactContent{}, fmt.Errorf("version %d of %s/%s came back as %d bytes whose sha256 is not its digest %s, so nothing was written",
			version, record, name, len(content.Bytes), content.Digest)
	}
	return content, nil
}

// sha256Digest is content's digest as a version's content_digest writes it.
func sha256Digest(content []byte) string {
	sum := sha256.Sum256(content)
	return "sha256:" + hex.EncodeToString(sum[:])
}

// replaceFile writes content to a file beside path and renames it over path, so path holds
// either its old bytes or all of the new ones.
func replaceFile(path string, content []byte) error {
	partial, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".*")
	if err != nil {
		return err
	}
	_, writeErr := partial.Write(content)
	closeErr := partial.Close()
	if err := errors.Join(writeErr, closeErr); err != nil {
		_ = os.Remove(partial.Name())
		return err
	}
	if err := os.Chmod(partial.Name(), 0o644); err != nil {
		_ = os.Remove(partial.Name())
		return err
	}
	if err := os.Rename(partial.Name(), path); err != nil {
		_ = os.Remove(partial.Name())
		return err
	}
	return nil
}

// byteSize is n in the largest binary unit that keeps it at one or more.
func byteSize(n int) string {
	switch {
	case n >= 1<<20:
		return fmt.Sprintf("%.1f MiB", float64(n)/(1<<20))
	case n >= 1<<10:
		return fmt.Sprintf("%.1f KiB", float64(n)/(1<<10))
	}
	return fmt.Sprintf("%d B", n)
}

// shortDigest is a digest's algorithm and its first twelve hex digits, as a table prints it.
func shortDigest(digest string) string {
	algorithm, hexDigits, found := strings.Cut(digest, ":")
	if !found || len(hexDigits) <= 12 {
		return digest
	}
	return algorithm + ":" + hexDigits[:12]
}
