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
// goes to the one repo declared, and is refused where two or more are, because
// it names none of them. A prefix that the registry knows, and that reached
// lacks, is refused rather than read as a path holding a colon.
func pathsByRepo(declared, reached, paths []string, registry *repos.Registry) (map[string][]string, error) {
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
		switch len(declared) {
		case 0:
			return nil, goclikit.UsageError(fmt.Errorf("--path %q needs the repo it is in; pass --repo", raw))
		case 1:
			assigned[declared[0]] = append(assigned[declared[0]], raw)
		default:
			return nil, goclikit.UsageError(fmt.Errorf("--path %q names no repo, and the issue declares %s; write it as <repo>:<path>, such as %s:%s",
				raw, strings.Join(declared, ", "), declared[0], raw))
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

// declaredFootprint is a new record's --repo and --path flags as the footprint
// its request sends: each repo a declared member with its paths, and none where
// no --repo is given.
func declaredFootprint(repoValues, paths []string) ([]api.DeclaredMember, error) {
	reached := distinctRepos(repoValues)
	registry, err := repos.Load(repos.DefaultPath())
	if err != nil {
		return nil, err
	}
	assigned, err := pathsByRepo(reached, reached, paths, registry)
	if err != nil {
		return nil, err
	}
	var members []api.DeclaredMember
	for _, repo := range reached {
		members = append(members, api.DeclaredMember{Repo: repo, Paths: assigned[repo]})
	}
	return members, nil
}

// footprintEdit is what an edit's --repo and --path flags ask of the issue's
// footprint. A --repo replaces the set of repos, and a --path the set of paths.
type footprintEdit struct {
	repos    []string
	setRepos bool
	paths    []string
	setPaths bool
}

// apply turns the edit into the body's footprint against the footprint as it
// stands, counting declared members as the API does. --repo names every repo
// the issue declares, so a commit's member it leaves out is removed. Without
// it, the declared repos stay, and a --path naming a commit's member declares
// that member. --path replaces the paths of the declared repos, and a repo the
// edit keeps keeps its paths unless --path names the set. The body sends the
// whole footprint, because the API removes each member it leaves out. So each
// commit's member that stays goes in it, and the API then counts that member
// as declared.
func (e footprintEdit) apply(current []api.FootprintMember, registry *repos.Registry, in *api.IssueUpdateInput) error {
	held := map[string][]string{}
	var declared, committed []string
	for _, member := range current {
		held[member.Repo] = member.Paths
		if member.JoinedBy == api.Declared {
			declared = append(declared, member.Repo)
		} else {
			committed = append(committed, member.Repo)
		}
	}
	wanted, reached := declared, append(slices.Clone(declared), committed...)
	if e.setRepos {
		wanted, reached = e.repos, e.repos
	}
	var assigned map[string][]string
	if e.setPaths {
		var err error
		if assigned, err = pathsByRepo(wanted, reached, e.paths, registry); err != nil {
			return err
		}
		for _, repo := range committed {
			if _, named := assigned[repo]; named && !slices.Contains(wanted, repo) {
				wanted = append(slices.Clone(wanted), repo)
			}
		}
	}
	members := make([]api.DeclaredMember, 0, len(current)+len(wanted))
	for _, repo := range wanted {
		member := api.DeclaredMember{Repo: repo, Paths: held[repo]}
		if e.setPaths {
			member.Paths = assigned[repo]
		}
		members = append(members, member)
	}
	for _, repo := range committed {
		if !e.setRepos && !slices.Contains(wanted, repo) {
			members = append(members, api.DeclaredMember{Repo: repo, Paths: held[repo]})
		}
	}
	in.Footprint = &members
	return nil
}
