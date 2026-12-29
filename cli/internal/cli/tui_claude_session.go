package cli

import (
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"

	tea "charm.land/bubbletea/v2"
	"github.com/datapointchris/gotermboard"
	"go.opentelemetry.io/otel/baggage"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/config"
	"github.com/datapointchris/slate/cli/internal/repos"
)

// sessionBrief opens the first message of the Claude session C opens on a record. It names the
// record by number alone, so the session reads the record's words as data with `slate show`.
const sessionBrief = "This is slate %[1]s %[2]d, opened from `slate tui`. `slate show %[2]d` prints it whole."

// sessionAsk asks the session to run the skill that the machine config names for the record's
// kind. It follows the brief rather than opening the message, because Claude Code hands every
// line after a leading slash command to the skill as its arguments. A skill's shell block would
// then run the note.
const sessionAsk = "Take it with `/%s %d`."

// sessionRecord is the record under a row's C, and the one repo its work is in, if any.
type sessionRecord struct {
	kind   string
	number int
	repo   string
}

// openSessionOnRecord is C on every tab: it asks for a note, then opens a Claude session on the
// record, the note ending its first message. Enter alone opens it with no note, and esc opens
// nothing. Where the session would run is settled before the question, so a missing checkout
// refuses before anything is typed. The skill is read from the machine config at each press, so
// an edit to it needs no restart.
func openSessionOnRecord(m *gotermboard.Model, record sessionRecord) tea.Cmd {
	if !takesASession(record.kind) {
		return nil
	}
	directory, fallback, err := sessionDirectory(record)
	if err != nil {
		m.Say(err.Error())
		return nil
	}
	on := strconv.Itoa(record.number)
	session := gotermboard.ClaudeSession{
		On: on, Dir: directory, Fallback: fallback,
		Brief: fmt.Sprintf(sessionBrief, record.kind, record.number), Env: sessionTelemetry(record.number),
	}
	asked := fmt.Sprintf("note for the session on %s %d, or enter for none:", record.kind, record.number)
	if skill := config.LoadMachineConfig().ClaudeSessionSkills[record.kind]; skill != "" {
		session.Ask = fmt.Sprintf(sessionAsk, skill, record.number)
		asked = fmt.Sprintf("note for the /%s session on %s %d, or enter for none:", skill, record.kind, record.number)
	}
	m.Ask(gotermboard.Question{
		Text: asked, Typed: true,
		Cancel: func() tea.Cmd {
			m.Say("no session opened on " + on)
			return nil
		},
		Answer: func(note string) tea.Cmd {
			session.Note = note
			return gotermboard.OpenClaudeSession(session)
		},
	})
	return nil
}

// takesASession says C opens a session on a record of kind.
func takesASession(kind string) bool {
	switch kind {
	case api.RecordKindIdea, api.RecordKindInitiative, api.RecordKindIssue:
		return true
	}
	return false
}

// sessionTelemetry joins the session C opens to its record and to the flow slate runs in, through
// resource attributes, because an interactive Claude session ignores an incoming trace. The
// record goes under the name slate's spans give it, and each member of the baggage slate
// inherited goes on as it came, so slate names no key of its caller's. The caller that named
// slate stays behind, because the session's own calls are not that caller's. The attributes slate
// inherited stay ahead of them, less each pair whose key slate sets.
func sessionTelemetry(number int) []string {
	set := []resourceAttribute{{key: "slate.record.number", value: strconv.Itoa(number)}}
	flow := withoutCaller(os.Getenv("BAGGAGE"))
	carried, _ := baggage.Parse(flow)
	members := carried.Members()
	slices.SortFunc(members, func(a, b baggage.Member) int { return strings.Compare(a.Key(), b.Key()) })
	for _, member := range members {
		set = append(set, resourceAttribute{key: member.Key(), value: member.Value()})
	}
	env := []string{"OTEL_RESOURCE_ATTRIBUTES=" + resourceAttributes(os.Getenv("OTEL_RESOURCE_ATTRIBUTES"), set)}
	if flow != "" {
		env = append(env, "BAGGAGE="+flow)
	}
	return env
}

// withoutCaller is a BAGGAGE value less its callerBaggageKey member, each other member as it came.
func withoutCaller(flow string) string {
	var kept []string
	for member := range strings.SplitSeq(flow, ",") {
		if key, _, _ := strings.Cut(member, "="); strings.TrimSpace(key) != callerBaggageKey {
			kept = append(kept, member)
		}
	}
	return strings.Join(kept, ",")
}

type resourceAttribute struct{ key, value string }

// resourceAttributes is inherited's pairs, less any whose key set names, then set's, so a key
// appears once and holds slate's value. Each value is percent-encoded as the variable's W3C
// baggage format asks. Of two in set with one key the first wins, and an attribute with an
// empty value, or a key that format cannot carry, is left out and replaces nothing.
func resourceAttributes(inherited string, set []resourceAttribute) string {
	named := map[string]bool{}
	var pairs []string
	for _, attribute := range set {
		member, err := baggage.NewMemberRaw(attribute.key, attribute.value)
		if err != nil || attribute.value == "" || named[attribute.key] {
			continue
		}
		named[attribute.key] = true
		pairs = append(pairs, member.String())
	}
	var kept []string
	for pair := range strings.SplitSeq(inherited, ",") {
		key, _, _ := strings.Cut(pair, "=")
		if strings.TrimSpace(pair) != "" && !named[strings.TrimSpace(key)] {
			kept = append(kept, pair)
		}
	}
	return strings.Join(append(kept, pairs...), ",")
}

// sessionDirectory is where C opens Claude: the checkout the registry names for the record's
// repo, else the board's own directory with why it fell back. A checkout named and missing
// opens nothing, so a session never plans against another repo's code.
func sessionDirectory(record sessionRecord) (directory, fallback string, err error) {
	if record.repo != "" {
		registry, err := repos.Load(repos.DefaultPath())
		if err != nil {
			return "", "", err
		}
		if checkout, named := registry.Checkout(record.repo); named {
			if info, err := os.Stat(checkout); err != nil || !info.IsDir() {
				return "", "", fmt.Errorf("%s is not checked out at %s, so no session opened on %d", record.repo, checkout, record.number)
			}
			return checkout, "", nil
		}
	}
	here, err := os.Getwd()
	if err != nil {
		return "", "", fmt.Errorf("no directory to open a session on %d in: %w", record.number, err)
	}
	if record.repo == "" {
		return here, fmt.Sprintf("%d names no one repo", record.number), nil
	}
	return here, "the repo registry names no checkout of " + record.repo, nil
}
