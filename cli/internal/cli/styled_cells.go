package cli

import (
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/datapointchris/gotermstyle"
	"golang.org/x/term"

	"github.com/datapointchris/slate/cli/internal/api"
)

// The table cells here are padded by hand rather than through text/tabwriter,
// because tabwriter counts an escape sequence as visible width and one colored
// cell shifts every column after it. Each helper measures the plain string in
// runes and colors it afterwards, so the pad is never dyed.

func padRight(s string, width int) string {
	if n := utf8.RuneCountInString(s); n < width {
		return s + strings.Repeat(" ", width-n)
	}
	return s
}

func padLeft(s string, width int) string {
	if n := utf8.RuneCountInString(s); n < width {
		return strings.Repeat(" ", width-n) + s
	}
	return s
}

func widest(values []string) int {
	width := 0
	for _, v := range values {
		width = max(width, utf8.RuneCountInString(v))
	}
	return width
}

// lastColumnStart is the column a row's last cell starts at, after cells of
// these widths, each followed by a two-space gap.
func lastColumnStart(widths []int) int {
	start := 0
	for _, width := range widths {
		start += width + 2
	}
	return start
}

func paint(color func(string) string, text string, width int) string {
	return color(text) + strings.Repeat(" ", max(width-utf8.RuneCountInString(text), 0))
}

// bandCode is the color a band's name and its group header take. The two
// fastest paybacks get a hue, quarter is bright, and the slower bands and the
// unscored stay in the terminal's own foreground.
func bandCode(band string) string {
	switch band {
	case "week":
		return gotermstyle.CodeRed
	case "month":
		return gotermstyle.CodeYellow
	case "quarter":
		return gotermstyle.CodeWhite
	default:
		return ""
	}
}

func bandColor(p gotermstyle.Palette, band string) func(string) string {
	code := bandCode(band)
	return func(text string) string { return p.Paint(code, text) }
}

// bandCell is a band as a row prints it, starred where the score it reads is
// another record's. An API older than bands answers none, which prints as a
// dash rather than as a band it never read.
func bandCell(band string, inheritedFrom *int) string {
	if band == "" {
		band = "—"
	}
	if inheritedFrom != nil {
		return band + "*"
	}
	return band
}

// scoreLine is a record's band and effective score, whose score it is where
// not its own, and the score it was placed at where that prints otherwise.
func scoreLine(standing api.ScoreStanding) string {
	line := bandCell(string(standing.EffectiveBand), nil)
	effective := ""
	if standing.EffectiveScore != nil {
		effective = strconv.FormatFloat(*standing.EffectiveScore, 'f', 2, 64)
		line += ", score " + effective
	}
	if standing.ScoreInheritedFrom != nil {
		line += " of #" + strconv.Itoa(*standing.ScoreInheritedFrom)
	}
	switch {
	case standing.PlacedScore != nil:
		if placed := strconv.FormatFloat(*standing.PlacedScore, 'f', 2, 64); placed != effective {
			line += ", placed at " + placed
		}
	case standing.EffectiveScore != nil:
		line += ", not placed until the next upkeep pass"
	}
	return line
}

// noteInheritedScore explains a table's * on stderr, when a row carries one.
func noteInheritedScore(out io.Writer, starred bool) {
	if starred {
		_, _ = fmt.Fprintln(out, "\n* the score of its initiative, its parent, or the work waiting on it")
	}
}

// clipsToTerminal reports whether rows written to out are clipped to the
// terminal. Piped and redirected output is read whole by whatever reads it.
// A table's last cell, most often a title, is the one clipped, so each row
// keeps to one line and its columns stay aligned.
func clipsToTerminal(out io.Writer) bool {
	file, ok := out.(*os.File)
	return ok && term.IsTerminal(int(file.Fd()))
}
