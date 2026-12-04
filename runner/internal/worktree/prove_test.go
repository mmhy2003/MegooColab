package worktree

import (
	"context"
	"os/exec"
	"path/filepath"
	"testing"
)

// withOrigin gives repo a bare origin.git with its HEAD pushed as main.
func withOrigin(t *testing.T, repo string) (origin string) {
	t.Helper()
	origin = filepath.Join(t.TempDir(), "origin.git")
	runGit(t, repo, "init", "-q", "--bare", origin)
	runGit(t, repo, "remote", "add", "origin", origin)
	runGit(t, repo, "push", "-q", "origin", "HEAD:refs/heads/main")
	return origin
}

// proveWorktree makes origin.git, a clone repo with main pushed, and the
// worktree MC-1 on megoo/MC-1-t with one commit of its own.
func proveWorktree(t *testing.T) (origin, repo, path, commit string) {
	t.Helper()
	repo = newRepo(t)
	origin = withOrigin(t, repo)
	path, _, err := Ensure(context.Background(), nil, repo, t.TempDir(), "a1", "MC-1", "t")
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(path, "b.txt"), "b")
	runGit(t, path, "add", "b.txt")
	runGit(t, path, "commit", "-q", "-m", "work")
	return origin, repo, path, runGit(t, path, "rev-parse", "HEAD")
}

func safe(t *testing.T, p *Prover, repo, commit string, merged ...string) string {
	t.Helper()
	return p.Safe(context.Background(), repo, commit, "megoo/MC-1-", merged)
}

func TestSafeWhenPushed(t *testing.T) {
	_, repo, path, commit := proveWorktree(t)
	runGit(t, path, "push", "-q", "origin", "megoo/MC-1-t")
	if why := safe(t, NewProver(), repo, commit); why != "" {
		t.Errorf("pushed: why = %q", why)
	}
}

func TestUnsafeWhenOnlyLocal(t *testing.T) {
	_, repo, _, commit := proveWorktree(t)
	if why := safe(t, NewProver(), repo, commit); why != "1 commits are not on origin" {
		t.Errorf("local only: why = %q", why)
	}
}

func TestDeletedRemoteBranchDoesNotCount(t *testing.T) {
	origin, repo, path, commit := proveWorktree(t)
	runGit(t, path, "push", "-q", "origin", "megoo/MC-1-t")
	runGit(t, repo, "fetch", "-q", "origin")
	runGit(t, origin, "branch", "-D", "megoo/MC-1-t")
	runGit(t, repo, "rev-parse", "--verify", "refs/remotes/origin/megoo/MC-1-t")
	if why := safe(t, NewProver(), repo, commit); why == "" {
		t.Error("a branch origin no longer has counted as safe")
	}
}

func TestSafeInAnotherLocalBranch(t *testing.T) {
	_, repo, _, commit := proveWorktree(t)
	runGit(t, repo, "branch", "megoo/MC-1-other", commit)
	if why := safe(t, NewProver(), repo, commit); why == "" {
		t.Error("a branch of the task's own prefix counted as safe")
	}
	runGit(t, repo, "branch", "keep", commit)
	if why := safe(t, NewProver(), repo, commit); why != "" {
		t.Errorf("in branch keep: why = %q", why)
	}
}

func TestSafeWhenMergedHead(t *testing.T) {
	origin, repo, path, commit := proveWorktree(t)
	runGit(t, path, "push", "-q", "origin", "megoo/MC-1-t")
	runGit(t, origin, "branch", "-D", "megoo/MC-1-t")
	if why := safe(t, NewProver(), repo, commit, commit); why != "" {
		t.Errorf("the merged head itself: why = %q", why)
	}

	// a child commit that only origin has, under a ref the default fetch skips
	head := runGit(t, repo, "commit-tree", "-p", commit, "-m", "merge", commit+"^{tree}")
	runGit(t, repo, "push", "-q", "origin", head+":refs/pull/1/head")
	runGit(t, repo, "reflog", "expire", "--expire=now", "--all")
	runGit(t, repo, "gc", "-q", "--prune=now")
	if err := exec.Command("git", "-C", repo, "cat-file", "-e", head+"^{commit}").Run(); err == nil {
		t.Fatal("the merged head is still in the clone")
	}
	if why := safe(t, NewProver(), repo, commit, head); why != "" {
		t.Errorf("ancestor of a fetchable merged head: why = %q", why)
	}

	other := runGit(t, repo, "rev-parse", "HEAD")
	if why := safe(t, NewProver(), repo, commit, other); why == "" {
		t.Error("a merged head that does not hold the commit counted as safe")
	}
}

func TestOriginUnreachable(t *testing.T) {
	origin, repo, path, commit := proveWorktree(t)
	runGit(t, path, "push", "-q", "origin", "megoo/MC-1-t")
	runGit(t, repo, "remote", "set-url", "origin", filepath.Join(t.TempDir(), "missing.git"))
	p := NewProver()
	if why := safe(t, p, repo, commit); why != KeepOriginUnreachable {
		t.Errorf("missing origin: why = %q", why)
	}
	runGit(t, repo, "remote", "set-url", "origin", origin)
	if why := safe(t, p, repo, commit); why != KeepOriginUnreachable {
		t.Errorf("same pass asked origin again: why = %q", why)
	}
	if len(p.origins) != 1 {
		t.Errorf("origins cached = %d, want 1", len(p.origins))
	}
	if why := safe(t, NewProver(), repo, commit); why != "" {
		t.Errorf("next pass, origin fixed: why = %q", why)
	}
}

func TestNoOriginRemote(t *testing.T) {
	_, repo, _, commit := proveWorktree(t)
	runGit(t, repo, "remote", "remove", "origin")
	if why := safe(t, NewProver(), repo, commit); why != KeepOriginUnreachable {
		t.Errorf("no origin: why = %q", why)
	}
}
