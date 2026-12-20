package cli

import (
	"fmt"
	"slices"
	"strings"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/repos"
)

// footprintRepoHelp is the help --repo carries where it may repeat, one for each repo a change reaches.
const footprintRepoHelp = "Repo the change reaches, by registry name (repeatable, one per repo)"

// footprintPathHelp is the help --path carries beside a --repo that repeats.
const footprintPathHelp = "File or directory it changes, from its repo's root (repeatable; <repo>:<path> names the repo, which two or more repos need)"

// pathsByRepo assigns each --path to the repo it is in. A path written
// <repo>:<path> goes to that repo, which must be one of reached. A bare path
// goes to the one repo reached, and is refused where two or more are, because
// it names none of them. A prefix that the registry knows, and that reached
// lacks, is refused rather than read as a path holding a colon.
func pathsByRepo(reached, paths []string, registry *repos.Registry) (map[string][]string, error) {
	assigned := map[string][]string{}
	for _, raw := range paths {
		if repo, path, named := strings.Cut(raw, ":"); named {
			switch {
			case slices.Contains(reached, repo):
				if strings.TrimSpace(path) == "" {
					return nil, goclikit.UsageError(fmt.Errorf("--path %q names repo %s and no path in it", raw, repo))
				}
				assigned[repo] = append(assigned[repo], path)
				continue
			case registry.Knows(repo):
				return nil, goclikit.UsageError(fmt.Errorf("--path %q names repo %s, which the issue does not reach; name it in --repo, which takes every repo the issue reaches", raw, repo))
			}
		}
		switch len(reached) {
		case 0:
			return nil, goclikit.UsageError(fmt.Errorf("--path %q needs the repo it is in; pass --repo", raw))
		case 1:
			assigned[reached[0]] = append(assigned[reached[0]], raw)
		default:
			return nil, goclikit.UsageError(fmt.Errorf("--path %q names no repo, and the issue reaches %s; write it as <repo>:<path>, such as %s:%s",
				raw, strings.Join(reached, ", "), reached[0], raw))
		}
	}
	return assigned, nil
}

// distinctRepos is each non-empty --repo value once, in the order given.
func distinctRepos(values []string) []string {
	var distinct []string
	for _, value := range values {
		if value = strings.TrimSpace(value); value != "" && !slices.Contains(distinct, value) {
			distinct = append(distinct, value)
		}
	}
	return distinct
}

// footprintBody is a new record's --repo and --path flags as its request
// names them. One repo or none takes repo and paths, as every API release
// reads them, and two or more take footprint, each repo with its paths.
type footprintBody struct {
	repo      *string
	paths     []string
	footprint []api.DeclaredMember
}

func declaredFootprint(repoValues, paths []string) (footprintBody, error) {
	reached := distinctRepos(repoValues)
	registry, err := repos.Load(repos.DefaultPath())
	if err != nil {
		return footprintBody{}, err
	}
	assigned, err := pathsByRepo(reached, paths, registry)
	if err != nil {
		return footprintBody{}, err
	}
	switch len(reached) {
	case 0:
		return footprintBody{}, nil
	case 1:
		return footprintBody{repo: &reached[0], paths: assigned[reached[0]]}, nil
	}
	members := make([]api.DeclaredMember, len(reached))
	for i, repo := range reached {
		members[i] = api.DeclaredMember{Repo: repo, Paths: assigned[repo]}
	}
	return footprintBody{footprint: members}, nil
}

// footprintEdit is what an edit's --repo and --path flags ask of the issue's
// footprint. A --repo replaces the set of repos, and a --path the set of paths.
type footprintEdit struct {
	repos    []string
	setRepos bool
	paths    []string
	setPaths bool
}

// apply turns the edit into the body's fields against the footprint as it
// stands. A repo the edit keeps keeps its paths unless --path names the set. An
// issue reaching one repo before and after takes repo and paths, as every API
// release reads them. Any other edit sends the whole footprint, which replaces
// every member, a commit's included.
func (e footprintEdit) apply(current []api.FootprintMember, registry *repos.Registry, in *api.IssueUpdateInput, clear *[]string) error {
	held := map[string][]string{}
	reached := make([]string, 0, len(current))
	for _, member := range current {
		held[member.Repo] = member.Paths
		reached = append(reached, member.Repo)
	}
	if e.setRepos {
		reached = e.repos
	}
	members := make([]api.DeclaredMember, len(reached))
	for i, repo := range reached {
		members[i] = api.DeclaredMember{Repo: repo, Paths: held[repo]}
	}
	if e.setPaths {
		assigned, err := pathsByRepo(reached, e.paths, registry)
		if err != nil {
			return err
		}
		for i := range members {
			members[i].Paths = assigned[members[i].Repo]
		}
	}
	if len(current) <= 1 && len(members) <= 1 {
		if e.setRepos && len(members) == 1 {
			in.Repo = &members[0].Repo
		}
		if e.setPaths && len(members) == 1 {
			paths := append([]string{}, members[0].Paths...)
			in.Paths = &paths
		}
		return nil
	}
	in.Repo, in.Paths = nil, nil
	*clear = slices.DeleteFunc(*clear, func(field string) bool { return field == "repo" })
	in.Footprint = &members
	return nil
}
