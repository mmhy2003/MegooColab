package worktree

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// removeWorktree makes origin.git, a clone repo with main pushed, and agent a1's worktree MC-1 under cacheRoot
// on megoo/MC-1-t with one commit of its own, pushed.
func removeWorktree(t *testing.T) (repo, cacheRoot, path string) {
	t.Helper()
	repo = newRepo(t)
	withOrigin(t, repo)
	cacheRoot = t.TempDir()
	path, _, err := Ensure(context.Background(), nil, repo, cacheRoot, "a1", "MC-1", "t")
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(path, "b.txt"), "b")
	runGit(t, path, "add", "b.txt")
	runGit(t, path, "commit", "-q", "-m", "work")
	runGit(t, path, "push", "-q", "origin", "megoo/MC-1-t")
	return repo, cacheRoot, path
}

func remove(t *testing.T, repo, path, cacheRoot string, logw *bytes.Buffer) []string {
	t.Helper()
	deleted, err := Remove(context.Background(), repo, path, "MC-1", cacheRoot, NewProver(), nil, logw)
	if err != nil {
		t.Fatalf("Remove: %v (log %q)", err, logw)
	}
	return deleted
}

func hasBranch(repo, branch string) bool {
	return exec.Command("git", "-C", repo, "show-ref", "--verify", "--quiet", "refs/heads/"+branch).Run() == nil
}

func gone(t *testing.T, repo, path string) {
	t.Helper()
	if _, err := os.Lstat(path); err == nil {
		t.Errorf("%s is still there", path)
	}
	if registered, _, err := worktreeEntry(repo, path); err != nil || registered {
		t.Errorf("%s still registered (err %v)", path, err)
	}
}

func TestRemoveDeletesWorktreeAndSafeBranch(t *testing.T) {
	repo, cacheRoot, path := removeWorktree(t)
	var log bytes.Buffer
	deleted := remove(t, repo, path, cacheRoot, &log)
	gone(t, repo, path)
	if strings.Contains(runGit(t, repo, "worktree", "list"), path) {
		t.Errorf("git worktree list still names %s", path)
	}
	if hasBranch(repo, "megoo/MC-1-t") {
		t.Error("megoo/MC-1-t was kept")
	}
	if want := []string{"megoo/MC-1-t"}; !reflect.DeepEqual(deleted, want) {
		t.Errorf("deleted = %v, want %v", deleted, want)
	}
}

func TestRemoveKeepsUnsafeBranch(t *testing.T) {
	repo, cacheRoot, path := removeWorktree(t)
	write(t, filepath.Join(path, "c.txt"), "c")
	runGit(t, path, "add", "c.txt")
	runGit(t, path, "commit", "-q", "-m", "unpushed")
	runGit(t, path, "checkout", "-q", "--detach", "HEAD~1")
	var log bytes.Buffer
	deleted := remove(t, repo, path, cacheRoot, &log)
	gone(t, repo, path)
	if !hasBranch(repo, "megoo/MC-1-t") {
		t.Error("the branch with an unpushed commit was deleted")
	}
	if len(deleted) != 0 {
		t.Errorf("deleted = %v", deleted)
	}
	if want := "worktree: kept branch megoo/MC-1-t: 1 commits are not on origin"; !strings.Contains(log.String(), want) {
		t.Errorf("log = %q, want %q", log.String(), want)
	}
}

func TestBranchGoesWithTheLastWorktree(t *testing.T) {
	repo, cacheRoot, a1 := removeWorktree(t)
	a2, _, err := Ensure(context.Background(), nil, repo, cacheRoot, "a2", "MC-1", "t")
	if err != nil {
		t.Fatal(err)
	}
	var log bytes.Buffer
	if deleted := remove(t, repo, a1, cacheRoot, &log); len(deleted) != 0 {
		t.Errorf("first removal deleted %v", deleted)
	}
	gone(t, repo, a1)
	if !hasBranch(repo, "megoo/MC-1-t") {
		t.Fatal("the branch went while a2's worktree still needs it")
	}
	deleted := remove(t, repo, a2, cacheRoot, &log)
	gone(t, repo, a2)
	if want := []string{"megoo/MC-1-t"}; !reflect.DeepEqual(deleted, want) {
		t.Errorf("last removal deleted %v, want %v", deleted, want)
	}
}

func TestRemoveFinishesAHalfRemovedWorktree(t *testing.T) {
	repo, cacheRoot, path := removeWorktree(t)
	if err := os.RemoveAll(path); err != nil {
		t.Fatal(err)
	}
	var log bytes.Buffer
	deleted := remove(t, repo, path, cacheRoot, &log)
	gone(t, repo, path)
	if want := []string{"megoo/MC-1-t"}; !reflect.DeepEqual(deleted, want) {
		t.Errorf("deleted = %v, want %v", deleted, want)
	}
}
