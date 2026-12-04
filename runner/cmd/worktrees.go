package cmd

import (
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/mmhy2003/megoocolab/runner/internal/config"
	"github.com/mmhy2003/megoocolab/runner/internal/prune"
)

func newWorktreesCmd() *cobra.Command {
	c := &cobra.Command{
		Use:   "worktrees",
		Short: "Manage the task worktrees this runner made",
	}
	c.AddCommand(newWorktreesPruneCmd())
	return c
}

func newWorktreesPruneCmd() *cobra.Command {
	var (
		dryRun    bool
		olderThan string
	)
	c := &cobra.Command{
		Use:   "prune",
		Short: "Remove the worktrees of finished tasks that are safe to remove",
		Long: "Asks the server which of this machine's worktrees belong to finished tasks, and removes each one\n" +
			"whose retention has passed and that holds no uncommitted work and no commit that exists nowhere else.",
		Args: cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			cfg, err := loadLogin()
			if err != nil {
				return err
			}
			retention := pruneRetention(cfg)
			if olderThan != "" {
				if retention, err = parseOlderThan(olderThan); err != nil {
					return err
				}
			}
			root, err := cacheRoot()
			if err != nil {
				return err
			}

			out := cmd.OutOrStdout()
			removed, kept := 0, 0
			_, err = prune.Pass(cmd.Context(), prune.Options{
				CacheRoot:  root,
				ServerURL:  cfg.URL,
				Token:      cfg.Token,
				HTTPClient: &http.Client{Timeout: 60 * time.Second},
				Retention:  retention,
				DryRun:     dryRun,
				Log:        io.Discard,
				OnResult: func(r prune.Result) {
					label := "kept"
					switch {
					case r.Removed && dryRun:
						label, removed = "would remove", removed+1
					case r.Removed:
						label, removed = "removed", removed+1
					default:
						kept++
					}
					name := r.Entry.Key
					if !r.Removed && r.Why == prune.KeepUnknown {
						name = agentPrefix(r.Entry.AgentID) + "…/" + r.Entry.Key
					}
					fmt.Fprintf(out, "%-13s %-10s %s\n", label, name, r.Why)
				},
			})
			if err != nil {
				fmt.Fprintln(cmd.ErrOrStderr(), "megoocolab-runner worktrees:", err)
				return exitError{1}
			}
			if dryRun {
				fmt.Fprintf(out, "would remove %d worktrees, keep %d\n", removed, kept)
			} else {
				fmt.Fprintf(out, "removed %d worktrees, kept %d\n", removed, kept)
			}
			return nil
		},
	}
	c.Flags().BoolVar(&dryRun, "dry-run", false, "print what would be removed, and remove nothing")
	c.Flags().StringVar(&olderThan, "older-than", "",
		"remove worktrees released at least this long ago, such as 7d or 36h (default: worktree_retention_days)")
	return c
}

// pruneRetention is the retention from runner.json, or the default when automatic removal is off.
func pruneRetention(cfg config.Config) time.Duration {
	d, auto := cfg.Retention()
	if !auto {
		return config.DefaultRetentionDays * 24 * time.Hour
	}
	return d
}

// parseOlderThan reads a duration with an extra "d" unit for days: 7d, 36h, 1h30m.
func parseOlderThan(s string) (time.Duration, error) {
	var (
		d   time.Duration
		err error
	)
	if days, ok := strings.CutSuffix(s, "d"); ok {
		var n int
		n, err = strconv.Atoi(days)
		d = time.Duration(n) * 24 * time.Hour
	} else {
		d, err = time.ParseDuration(s)
	}
	if err == nil && d < 0 {
		err = errors.New("negative")
	}
	if err != nil {
		return 0, fmt.Errorf("--older-than %q: want a duration such as 7d or 36h", s)
	}
	return d, nil
}

// agentPrefix shortens an agent's folder name to its first 4 characters.
func agentPrefix(agent string) string {
	if len(agent) <= 4 {
		return agent
	}
	return agent[:4]
}
