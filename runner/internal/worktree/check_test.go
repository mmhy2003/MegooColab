package worktree

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

// checkWorktree makes repo, with main pushed to its origin, and its worktree
// for MC-1 on megoo/MC-1-t.
func checkWorktree(t *testing.T) (repo, path string) {
	t.Helper()
	repo = newRepo(t)
	withOrigin(t, repo)
	path, _, err := Ensure(context.Background(), nil, repo, t.TempDir(), "a1", "MC-1", "t")
	if err != nil {
		t.Fatal(err)
	}
	return repo, path
}

func write(t *testing.T, p, s string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(s), 0o644); err != nil {
		t.Fatal(err)
	}
}

func check(t *testing.T, path string) string {
	t.Helper()
	_, why := Check(context.Background(), path, "MC-1", NewProver(), nil)
	return why
}

func TestRepoOfFindsTheClone(t *testing.T) {
	repo, path := checkWorktree(t)
	got, err := RepoOf(path)
	if err != nil {
		t.Fatal(err)
	}
	if canon(got) != canon(repo) {
		t.Fatalf("RepoOf = %q, want %q", got, repo)
	}

	missing := t.TempDir()
	if _, err := RepoOf(missing); err == nil {
		t.Error("no .git file: no error")
	}

	nothing := t.TempDir()
	write(t, filepath.Join(nothing, ".git"), "gitdir: "+filepath.Join(nothing, "gone")+"\n")
	if _, err := RepoOf(nothing); err == nil {
		t.Error("gitdir naming nothing: no error")
	}

	odd := t.TempDir()
	admin := filepath.Join(odd, "common", "worktrees", "x")
	write(t, filepath.Join(admin, "commondir"), "../..\n")
	write(t, filepath.Join(odd, "wt", ".git"), "gitdir: "+admin+"\n")
	if _, err := RepoOf(filepath.Join(odd, "wt")); err == nil {
		t.Error("common dir not named .git: no error")
	}
}

func TestCheckKeepsBrokenOrUnregistered(t *testing.T) {
	_, path := checkWorktree(t)
	if err := os.Remove(filepath.Join(path, ".git")); err != nil {
		t.Fatal(err)
	}
	if why := check(t, path); why != KeepNoRepo {
		t.Errorf("no .git file: why = %q", why)
	}

	repo, path := checkWorktree(t)
	gitFile, err := os.ReadFile(filepath.Join(path, ".git"))
	if err != nil {
		t.Fatal(err)
	}
	runGit(t, repo, "worktree", "remove", "--force", path)
	write(t, filepath.Join(path, ".git"), string(gitFile))
	if why := check(t, path); why != KeepNoRepo {
		t.Errorf("unregistered: why = %q", why)
	}
}

func TestCheckKeepsGitLocked(t *testing.T) {
	repo, path := checkWorktree(t)
	runGit(t, repo, "worktree", "lock", "--reason", "mine", path)
	if why := check(t, path); why != KeepLocked {
		t.Errorf("locked: why = %q", why)
	}
	runGit(t, repo, "worktree", "unlock", path)
	runGit(t, repo, "worktree", "lock", path)
	if why := check(t, path); why != KeepLocked {
		t.Errorf("locked with no reason: why = %q", why)
	}
	runGit(t, repo, "worktree", "unlock", path)
	runGit(t, repo, "worktree", "lock", "--reason", initializingLock, path)
	if why := check(t, path); why != KeepNoRepo {
		t.Errorf("initializing: why = %q", why)
	}
}

func TestCheckKeepsUncommittedAndUntracked(t *testing.T) {
	_, path := checkWorktree(t)
	if why := check(t, path); why != "" {
		t.Fatalf("clean: why = %q", why)
	}
	write(t, filepath.Join(path, "a.txt"), "changed")
	if why := check(t, path); why != KeepUncommitted {
		t.Errorf("modified: why = %q", why)
	}

	_, path = checkWorktree(t)
	write(t, filepath.Join(path, "new.txt"), "x")
	if why := check(t, path); why != KeepUncommitted {
		t.Errorf("untracked: why = %q", why)
	}
}

func TestCheckIgnoresIgnoredFilesAndMegoocolab(t *testing.T) {
	repo := newRepo(t)
	write(t, filepath.Join(repo, ".gitignore"), "node_modules/\n")
	runGit(t, repo, "add", ".gitignore")
	runGit(t, repo, "commit", "-q", "-m", "ignore")
	withOrigin(t, repo)
	path, _, err := Ensure(context.Background(), nil, repo, t.TempDir(), "a1", "MC-1", "t")
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(path, "node_modules", "x"), "x")
	write(t, filepath.Join(path, ".megoocolab", "x"), "x")
	if why := check(t, path); why != "" {
		t.Errorf("why = %q", why)
	}
}

func TestCheckKeepsAStashOnItsBranch(t *testing.T) {
	_, path := checkWorktree(t)
	write(t, filepath.Join(path, "a.txt"), "changed")
	runGit(t, path, "stash", "push", "-q", "-m", "wip")
	if out := runGit(t, path, "status", "--porcelain"); out != "" {
		t.Fatalf("tree not clean: %q", out)
	}
	if why := check(t, path); why != KeepStash {
		t.Errorf("why = %q", why)
	}
}

func TestCheckKeepsAnUnsafeCommit(t *testing.T) {
	_, path := checkWorktree(t)
	write(t, filepath.Join(path, "b.txt"), "b")
	runGit(t, path, "add", "b.txt")
	runGit(t, path, "commit", "-q", "-m", "work")
	if why := check(t, path); why != "1 commits are not on origin" {
		t.Errorf("local commit: why = %q", why)
	}
	runGit(t, path, "push", "-q", "origin", "megoo/MC-1-t")
	if why := check(t, path); why != "" {
		t.Errorf("pushed: why = %q", why)
	}
}
