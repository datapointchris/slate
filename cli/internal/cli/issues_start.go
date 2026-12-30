package cli

import (
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/spf13/cobra"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/repos"
	"github.com/datapointchris/slate/cli/internal/workforest"
)

func newIssuesStartCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "start <issue>",
		Short: "Hold an issue and lay out its workforest, a worktree of each repo its footprint names",
		Long: "Holds the issue's claim at step build, unless this Claude Code session holds\n" +
			"it already, then lays out its workforest with `worktree forest new`: one\n" +
			"worktree of each member's checkout, as the repo registry names it, all on one\n" +
			"branch under one root. The root's .footprint.json carries the issue's number\n" +
			"as its label, which `diff`, `push` and `land` find the forest by.\n" +
			"\n" +
			"The branch is the issue's title, lowercase and hyphenated, never its number.\n" +
			"Run again on a standing forest, it adds each member that joined the issue\n" +
			"since, and changes nothing else. stderr names each member it added, and the\n" +
			"root is the last line on stdout.",
		Example: "  slate issues start 5288\n" +
			"  cd \"$(slate issues start 5288)\"",
		Args:        cobra.ExactArgs(1),
		Annotations: scopesForService(scopeRecordsRead, scopeClaimsHold),
		RunE: func(cmd *cobra.Command, args []string) error {
			client, err := newAPIClient(cmd)
			if err != nil {
				return handleAPIError(err)
			}
			issue, err := forestIssue(cmd, client, args[0])
			if err != nil {
				return err
			}
			footprint, err := forestFootprint(issue)
			if err != nil {
				return err
			}
			slug, at := workforest.Slug(issue.Spec.Title), ""
			standing, err := issueForest(issue)
			if err != nil {
				return err
			}
			if standing != nil {
				slug, at = standing.Slugged()
			} else if taken, err := workforest.Read(filepath.Join(workforest.ForestsDir(), slug)); err == nil {
				return fmt.Errorf("%s holds the forest labeled %s, and %d's title slugs to the same name; retitle %d, or drop that forest",
					taken.Path, taken.Footprint.Label, issue.Number, issue.Number)
			}
			if err := holdForBuild(cmd, client, issue); err != nil {
				return err
			}
			laid, err := workforest.Lay(cmd.Context(), slug, at, footprint)
			if err != nil {
				return err
			}
			for _, member := range laid.Added {
				_, _ = fmt.Fprintf(cmd.ErrOrStderr(), "added %s to %s\n", member, laid.Root.Path)
			}
			_, _ = fmt.Fprintln(cmd.OutOrStdout(), laid.Root.Path)
			return nil
		},
	}
}

// forestFootprint is the footprint file for the issue's forest: each member's
// checkout from the repo registry, and the paths the issue names in it.
func forestFootprint(issue carriedIssue) (workforest.Footprint, error) {
	path := repos.DefaultPath()
	registry, err := repos.Load(path)
	if err != nil {
		return workforest.Footprint{}, err
	}
	footprint := workforest.Footprint{Schema: workforest.FootprintSchema, Label: forestLabel(issue)}
	for _, member := range issue.Spec.Footprint {
		checkout, named := registry.Checkout(member.Repo)
		if !named {
			return workforest.Footprint{}, fmt.Errorf("%s has no checkout in the repo registry at %s; name its path there", member.Repo, path)
		}
		if checkout, err = filepath.Abs(checkout); err != nil {
			return workforest.Footprint{}, err
		}
		footprint.Members = append(footprint.Members, workforest.Member{
			Name: member.Repo, Checkout: checkout, Paths: append([]string{}, member.Paths...),
		})
	}
	return footprint, nil
}

// holdForBuild holds the issue's claim at step build, unless this session holds it already.
func holdForBuild(cmd *cobra.Command, client *api.Client, issue carriedIssue) error {
	session := os.Getenv(claudeCodeSessionEnv)
	if claim := issue.Status.Claim; claim != nil && claim.State == api.ClaimStateLive && session != "" && claim.Session != nil && *claim.Session == session {
		return nil
	}
	lease, err := claimLease(cmd, actorIdentity(), defaultClaimMinutes)
	if err != nil {
		return err
	}
	lease.Step = nonEmpty("build")
	written, err := client.HoldClaim(cmd.Context(), forestLabel(issue), lease, issueZone())
	if err != nil {
		return handleArgumentAPIError(err)
	}
	stderr := cmd.ErrOrStderr()
	for _, warning := range written.Warnings {
		_, _ = fmt.Fprintln(stderr, "Warning: "+warning.Message)
	}
	if summary := claimSummary("Holding", written.Claim, time.Now()); summary != "" {
		_, _ = fmt.Fprintln(stderr, summary)
	}
	for _, effect := range written.SideEffects {
		_, _ = fmt.Fprintln(stderr, "  "+effect.Message)
	}
	return nil
}
