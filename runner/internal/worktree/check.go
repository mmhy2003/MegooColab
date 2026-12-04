package worktree

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/mmhy2003/megoocolab/runner/internal/gitstate"
)

// Why the removal check keeps a worktree.
const (
	KeepNoRepo            = "repository not found"
	KeepLocked            = "locked with git worktree lock"
	KeepUncommitted       = "uncommitted changes"
	KeepStash             = "a stash on its branch"
	KeepOriginUnreachable = "origin unreachable"
)

// Prover tells whether a commit is safe. A placeholder until it proves anything:
// Check skips the commit check while it is nil.
type Prover struct{}

// RepoOf returns the clone a worktree belongs to: its .git file names the
// admin dir, whose commondir names the clone's .git.
func RepoOf(path string) (string, error) {
	b, err := os.ReadFile(filepath.Join(path, ".git"))
	if err != nil {
		return "", fmt.Errorf("worktree: %w", err)
	}
	admin, ok := strings.CutPrefix(strings.TrimSpace(string(b)), "gitdir:")
	if !ok {
		return "", fmt.Errorf("worktree: %s/.git names no gitdir", path)
	}
	if admin = strings.TrimSpace(admin); !filepath.IsAbs(admin) {
		admin = filepath.Join(path, admin)
	}
	c, err := os.ReadFile(filepath.Join(admin, "commondir"))
	if err != nil {
		return "", fmt.Errorf("worktree: %w", err)
	}
	common := strings.TrimSpace(string(c))
	if !filepath.IsAbs(common) {
		common = filepath.Join(admin, common)
	}
	common = filepath.Clean(common)
	if filepath.Base(common) != ".git" {
		return "", fmt.Errorf("worktree: common dir %q is not a .git", common)
	}
	return filepath.Dir(common), nil
}

// Check is the removal check after the use lock: repository known, nothing
// uncommitted, every commit safe. why is "" when the worktree may go.
func Check(ctx context.Context, path, key string, p *Prover, mergedHeads []string) (repo, why string) {
	repo, err := RepoOf(path)
	if err != nil {
		return "", KeepNoRepo
	}
	registered, lock, err := worktreeEntry(repo, path)
	switch {
	case err != nil || !registered || lock == initializingLock:
		return repo, KeepNoRepo
	case lock != "":
		return repo, KeepLocked
	}
	if err := gitstate.Pin(path, repo); err != nil {
		return repo, KeepNoRepo
	}
	st, err := gitstate.Read(path)
	if err != nil {
		return repo, KeepNoRepo
	}
	if st.Dirty {
		return repo, KeepUncommitted
	}
	prefix := "megoo/" + key + "-"
	if stashed, err := gitstate.StashedOn(path, prefix); stashed || err != nil {
		return repo, KeepStash
	}
	return repo, ""
}
