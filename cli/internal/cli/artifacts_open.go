package cli

import (
	"bytes"
	"context"
	_ "embed"
	"errors"
	"fmt"
	"html/template"
	"mime"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/config"
)

//go:embed artifacts_open_page.html.tmpl
var artifactsOpenPageSource string

// html/template escapes each value for the place it lands: a text node, an attribute or a URL.
var artifactsOpenPage = template.Must(template.New("page").Parse(artifactsOpenPageSource))

// openInBrowser hands a page to xdg-open, or to open on macOS.
var openInBrowser = openQuietly

// An artifact name follows the API's DOCUMENT_NAME_PATTERN, which keeps it safe as a path segment.
var (
	artifactNameShape   = regexp.MustCompile(`^[a-z0-9]+(-[a-z0-9]+)*$`)
	versionAddressShape = regexp.MustCompile(`^([0-9]+)/([a-z0-9]+(?:-[a-z0-9]+)*)@([0-9]+)$`)
	errNoCacheDirectory = errors.New("no cache directory: set XDG_CACHE_HOME or HOME")
)

func newArtifactsOpenCommand() *cobra.Command {
	var withIssues bool
	cmd := &cobra.Command{
		Use:   "open <record>",
		Short: "Open a record's artifacts as one local page, each build beside the version it was built to",
		Long: "Each artifact's newest version, and each version that one of them was built to on\n" +
			"any record, downloads under $XDG_CACHE_HOME/slate/artifacts/<record>/<name>/, one at\n" +
			"a time. A file already there whose sha256 is the version's digest sends no request,\n" +
			"so a second run reads no bytes.\n" +
			"\n" +
			"The page is written as <record>/index.html beside them, and its path is printed\n" +
			"before it goes to the browser. Each row sets a version beside every newest version\n" +
			"built to it, and says where a newer version of it exists. An image draws inline, an\n" +
			"HTML file runs in a sandboxed frame that cannot reach the page, and any other type\n" +
			"is a link. A version whose record was deleted shows its address and no file.\n" +
			"Where no browser starts, the command still succeeds, and stderr says why.",
		Example:     "  slate artifacts open 6718\n  slate artifacts open 6649 --with-issues",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead),
		RunE: func(cmd *cobra.Command, args []string) error {
			record, err := strconv.Atoi(strings.TrimPrefix(args[0], "#"))
			if err != nil || record < 1 {
				return goclikit.UsageError(fmt.Errorf("%q is no record number", args[0]))
			}
			return runArtifactsOpen(cmd, record, withIssues)
		},
	}
	cmd.Flags().BoolVar(&withIssues, "with-issues", false, "With an initiative, its issues' artifacts too")
	return cmd
}

func runArtifactsOpen(cmd *cobra.Command, record int, withIssues bool) error {
	client, err := newTransferClient(cmd)
	if err != nil {
		return handleAPIError(err)
	}
	ctx := cmd.Context()
	listed, err := client.ListArtifacts(ctx, strconv.Itoa(record), withIssues, nil)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	if len(listed) == 0 {
		_, _ = fmt.Fprintln(cmd.OutOrStdout(), "No artifacts.")
		return nil
	}
	dir := config.CachePath("artifacts")
	if dir == "" {
		return errNoCacheDirectory
	}
	newest := make([]shownVersion, len(listed))
	for i, artifact := range listed {
		if newest[i], err = listedVersion(artifact); err != nil {
			return err
		}
	}
	sources, err := withEveryBuiltToVersion(ctx, client, newest)
	if err != nil {
		return handleArgumentAPIError(err)
	}
	rows := pairByBuiltTo(newest, sources)
	for _, version := range shownOnce(rows) {
		if err := keepVersion(ctx, client, dir, version); err != nil {
			return handleArgumentAPIError(err)
		}
	}
	path := filepath.Join(dir, strconv.Itoa(record), "index.html")
	if err := writeArtifactsPage(path, dir, artifactsHeading(listed, record, withIssues), rows); err != nil {
		return err
	}
	_, _ = fmt.Fprintln(cmd.OutOrStdout(), path)
	if err := openInBrowser(path); err != nil {
		_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "No browser opened the page, so open %s yourself: %v\n", path, err)
	}
	return nil
}

// versionAddress is one version of an artifact, as <record>/<name>@<version> names it.
type versionAddress struct {
	Record  int
	Name    string
	Version int
}

func (a versionAddress) String() string { return fmt.Sprintf("%d/%s@%d", a.Record, a.Name, a.Version) }

func (a versionAddress) label() string { return fmt.Sprintf("%d/%s v%d", a.Record, a.Name, a.Version) }

func parseVersionAddress(text string) (versionAddress, error) {
	matched := versionAddressShape.FindStringSubmatch(text)
	if matched == nil {
		return versionAddress{}, fmt.Errorf("%q reads no <record>/<name>@<version>", text)
	}
	record, recordErr := strconv.Atoi(matched[1])
	version, versionErr := strconv.Atoi(matched[3])
	if err := errors.Join(recordErr, versionErr); err != nil {
		return versionAddress{}, fmt.Errorf("%q: %w", text, err)
	}
	return versionAddress{Record: record, Name: matched[2], Version: version}, nil
}

// shownVersion is one version the page draws. Newest is its artifact's newest version, past
// Version where a newer one exists. Gone is a version on a deleted record, known by address only.
type shownVersion struct {
	versionAddress
	ContentType   string
	ByteCount     int
	ContentDigest string
	BuiltTo       *versionAddress
	Newest        int
	Gone          bool
}

func shownFrom(at versionAddress, version api.ArtifactVersionSummary, newest int) shownVersion {
	return shownVersion{
		versionAddress: at, ContentType: version.ContentType, ByteCount: version.ByteCount,
		ContentDigest: version.ContentDigest, Newest: newest,
	}
}

func listedVersion(artifact api.ListedArtifact) (shownVersion, error) {
	if !artifactNameShape.MatchString(artifact.Name) {
		return shownVersion{}, fmt.Errorf("the API listed an artifact named %q, which is no artifact name", artifact.Name)
	}
	at := versionAddress{Record: artifact.RecordNumber, Name: artifact.Name, Version: artifact.Latest.Version}
	shown := shownFrom(at, artifact.Latest, artifact.Latest.Version)
	if text := strValue(artifact.Latest.BuiltTo); text != "" {
		source, err := parseVersionAddress(text)
		if err != nil {
			return shownVersion{}, fmt.Errorf("%s: its built_to %w", at, err)
		}
		shown.BuiltTo = &source
	}
	return shown, nil
}

// withEveryBuiltToVersion finds each version that a newest version was built to, by its address.
// One that is itself a newest version needs no read.
func withEveryBuiltToVersion(ctx context.Context, client *api.Client, newest []shownVersion) (map[versionAddress]shownVersion, error) {
	listed := make(map[versionAddress]shownVersion, len(newest))
	for _, version := range newest {
		listed[version.versionAddress] = version
	}
	sources := map[versionAddress]shownVersion{}
	for _, version := range newest {
		named := version.BuiltTo
		if named == nil {
			continue
		}
		if _, found := sources[*named]; found {
			continue
		}
		if same, found := listed[*named]; found {
			sources[*named] = same
			continue
		}
		source, err := readBuiltToVersion(ctx, client, *named)
		if err != nil {
			return nil, err
		}
		sources[*named] = source
	}
	return sources, nil
}

// readBuiltToVersion reads the version that a built_to names from its artifact. Once the source's
// record is deleted the address names nothing, and the read answers 404 with its reason.
func readBuiltToVersion(ctx context.Context, client *api.Client, named versionAddress) (shownVersion, error) {
	artifact, err := client.GetArtifact(ctx, strconv.Itoa(named.Record), named.Name)
	if reason, found := notFound(err); found && reason != "" {
		return shownVersion{versionAddress: named, Gone: true}, nil
	}
	if err != nil {
		return shownVersion{}, err
	}
	for _, version := range artifact.Versions {
		if version.Version == named.Version {
			return shownFrom(named, version, artifact.Versions[len(artifact.Versions)-1].Version), nil
		}
	}
	return shownVersion{versionAddress: named, Gone: true}, nil
}

// artifactRow is one version and every newest version built to it.
type artifactRow struct {
	Source shownVersion
	Builds []shownVersion
}

// pairByBuiltTo gives a row to each version that something was built to, and to each newest
// version built to nothing. Rows follow the list's order, at the first version that names each.
func pairByBuiltTo(newest []shownVersion, sources map[versionAddress]shownVersion) []artifactRow {
	var rows []artifactRow
	rowAt := map[versionAddress]int{}
	row := func(source shownVersion) int {
		at, found := rowAt[source.versionAddress]
		if !found {
			at = len(rows)
			rowAt[source.versionAddress] = at
			rows = append(rows, artifactRow{Source: source})
		}
		return at
	}
	for _, version := range newest {
		if version.BuiltTo != nil {
			at := row(sources[*version.BuiltTo])
			rows[at].Builds = append(rows[at].Builds, version)
		}
		if _, named := sources[version.versionAddress]; named || version.BuiltTo == nil {
			row(version)
		}
	}
	return rows
}

// shownOnce is each version that the rows draw, once, in the order they draw them.
func shownOnce(rows []artifactRow) []shownVersion {
	var shown []shownVersion
	seen := map[versionAddress]bool{}
	for _, row := range rows {
		for _, version := range append([]shownVersion{row.Source}, row.Builds...) {
			if !version.Gone && !seen[version.versionAddress] {
				seen[version.versionAddress] = true
				shown = append(shown, version)
			}
		}
	}
	return shown
}

func (v shownVersion) keptAt(dir string) string {
	return filepath.Join(dir, strconv.Itoa(v.Record), v.Name, strconv.Itoa(v.Version)+keptExtension(v.ContentType))
}

// keepVersion downloads v under dir, unless the file there already holds bytes of its digest.
func keepVersion(ctx context.Context, client *api.Client, dir string, v shownVersion) error {
	path := v.keptAt(dir)
	if held, err := os.ReadFile(path); err == nil && sha256Digest(held) == v.ContentDigest {
		return nil
	}
	content, err := readCheckedContent(ctx, client, strconv.Itoa(v.Record), v.Name, v.Version)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return fmt.Errorf("keep %s: %w", v.versionAddress, err)
	}
	if err := replaceFile(path, content.Bytes); err != nil {
		return fmt.Errorf("keep %s: %w", v.versionAddress, err)
	}
	return nil
}

// keptExtensions names the extension a browser reads a common type by, where mime's table sorts
// another first.
var keptExtensions = map[string]string{"text/html": ".html", "image/jpeg": ".jpg", "text/plain": ".txt"}

func keptExtension(contentType string) string {
	essence := mediaEssence(contentType)
	if extension, found := keptExtensions[essence]; found {
		return extension
	}
	if extensions, err := mime.ExtensionsByType(essence); err == nil && len(extensions) > 0 {
		return extensions[0]
	}
	return ""
}

func mediaEssence(contentType string) string {
	essence, _, err := mime.ParseMediaType(contentType)
	if err != nil {
		return ""
	}
	return essence
}

// artifactsHeading names the record the page opens, and its title where one of its own
// artifacts carries it.
func artifactsHeading(listed []api.ListedArtifact, record int, withIssues bool) pageHeading {
	heading := pageHeading{Kind: "record", Number: record, WithIssues: withIssues}
	if withIssues {
		heading.Kind = "initiative"
	}
	for _, artifact := range listed {
		if artifact.RecordNumber == record {
			heading.Kind, heading.Title = artifact.Record.Kind, artifact.Record.Title
			break
		}
	}
	return heading
}

type pageHeading struct {
	Kind       string
	Number     int
	Title      string
	WithIssues bool
}

type pageRow struct {
	Source pageFile
	Builds []pageFile
}

// pageFile is one version as the page draws it. Draw is image, frame or link, and empty for a
// version whose bytes are gone.
type pageFile struct {
	Label       string
	Newer       int
	Gone        bool
	Href        string
	Draw        string
	ContentType string
	Size        string
}

func writeArtifactsPage(path, dir string, heading pageHeading, rows []artifactRow) error {
	from := filepath.Dir(path)
	file := func(v shownVersion) (pageFile, error) {
		drawn := pageFile{Label: v.label(), Gone: v.Gone}
		if v.Newest > v.Version {
			drawn.Newer = v.Newest
		}
		if v.Gone {
			return drawn, nil
		}
		href, err := filepath.Rel(from, v.keptAt(dir))
		if err != nil {
			return pageFile{}, err
		}
		drawn.Href, drawn.ContentType, drawn.Size = filepath.ToSlash(href), v.ContentType, byteSize(v.ByteCount)
		switch essence := mediaEssence(v.ContentType); {
		case strings.HasPrefix(essence, "image/"):
			drawn.Draw = "image"
		case essence == "text/html":
			drawn.Draw = "frame"
		default:
			drawn.Draw = "link"
		}
		return drawn, nil
	}
	page := struct {
		Heading pageHeading
		Rows    []pageRow
	}{Heading: heading}
	for _, row := range rows {
		source, err := file(row.Source)
		if err != nil {
			return err
		}
		drawn := pageRow{Source: source}
		for _, build := range row.Builds {
			built, err := file(build)
			if err != nil {
				return err
			}
			drawn.Builds = append(drawn.Builds, built)
		}
		page.Rows = append(page.Rows, drawn)
	}
	var rendered bytes.Buffer
	if err := artifactsOpenPage.Execute(&rendered, page); err != nil {
		return fmt.Errorf("draw the artifacts page: %w", err)
	}
	if err := os.MkdirAll(from, 0o755); err != nil {
		return fmt.Errorf("write %s: %w", path, err)
	}
	if err := replaceFile(path, rendered.Bytes()); err != nil {
		return fmt.Errorf("write %s: %w", path, err)
	}
	return nil
}
