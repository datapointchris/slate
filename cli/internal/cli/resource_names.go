package cli

import (
	"fmt"
	"strconv"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/gofleetresources"
	"github.com/spf13/cobra"
)

// A record or worklog is named by its number, its worklog name, or its full name, such as
// slate/records/4048 or slate/worklogs/4941.2. gofleetresources parses a full name against
// the library's service-resource-collections-schema.json, so slate and fleet read one grammar.

const slateService = "slate"

// shown is what `slate show` reads: one record or worklog, or a whole collection of them.
type shown struct {
	// name is the full name, such as slate/records/4048 or slate/records for a collection.
	name string
	// collection is slate-records or slate-worklogs.
	collection string
	// ref is the number or worklog name the API takes, or "" for a collection. A ref that is no
	// name, such as #412, is sent as typed.
	ref string
}

func (s shown) isCollection() bool { return s.ref == "" }

func (s shown) isWorklog() bool { return s.collection == slateWorklogs }

// holds reports whether an event on subject belongs to what is shown.
func (s shown) holds(subject string) bool {
	if s.isCollection() {
		return strings.HasPrefix(subject, s.name+"/")
	}
	return subject == s.name
}

const (
	slateRecords  = "slate-records"
	slateWorklogs = "slate-worklogs"
)

func recordResourceName(number int) string { return "slate/records/" + strconv.Itoa(number) }

func worklogResourceName(name string) string { return "slate/worklogs/" + name }

// collectionName is the name of a collection as a whole: its name template without the id.
func collectionName(collection gofleetresources.Collection) string {
	return strings.TrimSuffix(collection.NameTemplate, "/{id}")
}

// parseShown reads what `slate show` was given: a number, #number or worklog name, a full name, or
// a collection's name. A name outside the grammar, or one naming
// another service's resource, is a usage error.
func parseShown(raw string) (shown, error) {
	collections := gofleetresources.DeclaredCollections()
	for _, collection := range collections.All() {
		if collection.Service == slateService && raw == collectionName(collection) {
			return shown{name: raw, collection: collection.Key}, nil
		}
	}
	if bare := strings.TrimPrefix(raw, "#"); isWorklogName(bare) {
		return shown{name: "slate/worklogs/" + bare, collection: slateWorklogs, ref: bare}, nil
	} else if isItemNumber(bare) {
		return shown{name: "slate/records/" + bare, collection: slateRecords, ref: bare}, nil
	}
	if !strings.Contains(raw, "/") {
		return shown{name: raw, collection: slateRecords, ref: raw}, nil
	}
	ref, collection, err := slateRef(raw)
	if err != nil {
		return shown{}, err
	}
	return shown{name: raw, collection: collection, ref: ref}, nil
}

// slateRef is the number or worklog name that a full name of slate's names, and its collection.
func slateRef(raw string) (ref, collection string, err error) {
	name, err := gofleetresources.ParseName(raw, gofleetresources.DeclaredCollections())
	if err != nil {
		return "", "", goclikit.UsageError(err)
	}
	if name.Service() != slateService {
		return "", "", goclikit.UsageError(fmt.Errorf("%s names a %s resource, and slate reads only its own: slate/records/<number> or slate/worklogs/<number>.<n>", raw, name.Service()))
	}
	return name.ID(), name.Collection().Key, nil
}

// isNameAttempt reports whether raw reads as a resource name, right or wrong: its first segment
// is a service that declares collections. Anything else, such as an initiative named with a
// slash, is passed on as typed.
func isNameAttempt(raw string) bool {
	service, _, found := strings.Cut(raw, "/")
	if !found {
		return false
	}
	for _, collection := range gofleetresources.DeclaredCollections().All() {
		if collection.Service == service {
			return true
		}
	}
	return false
}

// recordPlaceholders are the usage placeholders whose argument names a record or a worklog.
var recordPlaceholders = map[string]bool{
	"record": true, "issue": true, "initiative": true, "idea": true, "pursuit": true,
	"number": true, "worklog": true, "issue or initiative": true,
}

// recordPositions reads a command's usage line, such as `add <record> [<text>]`, and returns
// whether each positional argument names a record, and whether the last one repeats. The
// placeholders stop at the first flag, because a placeholder after one is that flag's value.
func recordPositions(use string) (positions []bool, repeats bool) {
	_, rest, _ := strings.Cut(use, " ")
	for rest = strings.TrimSpace(rest); rest != ""; rest = strings.TrimSpace(rest) {
		var group string
		switch rest[0] {
		case '<':
			end := strings.IndexByte(rest, '>')
			if end < 0 {
				return positions, repeats
			}
			group, rest = rest[:end+1], rest[end+1:]
		case '[':
			end := strings.IndexByte(rest, ']')
			if end < 0 {
				return positions, repeats
			}
			group, rest = rest[:end+1], rest[end+1:]
		default:
			return positions, repeats
		}
		repeats = strings.HasPrefix(rest, "...") || strings.Contains(group, "...")
		rest = strings.TrimPrefix(rest, "...")
		positions = append(positions, namesRecord(group))
	}
	return positions, repeats
}

// namesRecord reports whether any placeholder in a usage group, such as `[<number> | <worklog>]`,
// names a record.
func namesRecord(group string) bool {
	for rest := group; ; {
		start := strings.IndexByte(rest, '<')
		if start < 0 {
			return false
		}
		end := strings.IndexByte(rest[start:], '>')
		if end < 0 {
			return false
		}
		if recordPlaceholders[rest[start+1:start+end]] {
			return true
		}
		rest = rest[start+end+1:]
	}
}

// acceptResourceNames lets every command whose usage takes a record or a worklog take its full
// name too. Each such argument written as a slate name is read as its number or worklog name
// before the command's own argument check runs. A malformed name exits 2, naming the grammar and
// an example of each collection.
func acceptResourceNames(root *cobra.Command) {
	for _, cmd := range allCommands(root) {
		if cmd.RunE == nil || cmd.HasSubCommands() || cmd == root {
			continue
		}
		positions, repeats := recordPositions(cmd.Use)
		if !slicesContains(positions, true) {
			continue
		}
		checked := cmd.Args
		cmd.Args = func(c *cobra.Command, args []string) error {
			for i, arg := range args {
				named := i < len(positions) && positions[i] || repeats && i >= len(positions) && positions[len(positions)-1]
				if !named || !isNameAttempt(arg) {
					continue
				}
				ref, _, err := slateRef(arg)
				if err != nil {
					return err
				}
				args[i] = ref
			}
			if checked == nil {
				return nil
			}
			return checked(c, args)
		}
	}
}

func allCommands(root *cobra.Command) []*cobra.Command {
	all := []*cobra.Command{root}
	for _, child := range root.Commands() {
		all = append(all, allCommands(child)...)
	}
	return all
}

func slicesContains(values []bool, want bool) bool {
	for _, value := range values {
		if value == want {
			return true
		}
	}
	return false
}
