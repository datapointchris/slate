package cli

import (
	"strconv"
	"strings"

	tea "charm.land/bubbletea/v2"
	"github.com/datapointchris/gotermboard"
)

// claude is C: a Claude session on the row's initiative or issue, in its repo's checkout.
func (b *initiativesBoard) claude(m *gotermboard.Model) tea.Cmd {
	kind, number, _, ok := b.recordAt(m.Cursor())
	if !ok {
		return nil
	}
	return openSessionOnRecord(m, sessionRecord{kind: kind, number: number, repo: b.repoOf(kind, number)})
}

// repoOf is the one repo a record's work is in: an issue's first declared repo, or an
// initiative's where its issues name only one.
func (b *initiativesBoard) repoOf(kind string, number int) string {
	if kind == "issue" {
		issue, _ := b.issueAt(issueKey(number))
		return strValue(issue.Repo)
	}
	for _, initiative := range b.initiatives.Value().Initiatives {
		if initiative.Number == number && len(initiative.Repos) == 1 {
			return initiative.Repos[0]
		}
	}
	return ""
}

// openInBrowser is o on a pull request's row.
func (b *initiativesBoard) openInBrowser(m *gotermboard.Model) tea.Cmd {
	if link, ok := pullRequestAt(m.Cursor()); ok {
		return openWebLink(m, link)
	}
	return nil
}

// pullRequestKeyPrefix leads a pull request row's key, which ends in the link as recorded.
const pullRequestKeyPrefix = "pr:"

// pullRequestKey is a pull request row's key under an issue, which placement places
// where the grouping draws its initiative more than once.
func pullRequestKey(issue int, placement, link string) string {
	return pullRequestKeyPrefix + strconv.Itoa(issue) + placement + ":" + link
}

// pullRequestAt is the link a pull request row's key holds.
func pullRequestAt(key string) (string, bool) {
	rest, found := strings.CutPrefix(key, pullRequestKeyPrefix)
	if !found {
		return "", false
	}
	_, link, found := strings.Cut(rest, ":")
	return link, found
}

func onPullRequest(m *gotermboard.Model) bool {
	_, ok := pullRequestAt(m.Cursor())
	return ok
}
