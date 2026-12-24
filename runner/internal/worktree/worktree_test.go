package worktree

import (
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/gitstate"
)

func runGit(t *testing.T, dir string, args ...string) string {
	t.Helper()
	out, err := exec.Command("git", append([]string{"-C", dir}, args...)...).CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func newRepo(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	runGit(t, dir, "init", "-q")
	runGit(t, dir, "config", "user.name", "T")
	runGit(t, dir, "config", "user.email", "t@example.com")
	runGit(t, dir, "config", "commit.gpgsign", "false")
	if err := os.WriteFile(filepath.Join(dir, "a.txt"), []byte("a"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit(t, dir, "add", ".")
	runGit(t, dir, "commit", "-q", "-m", "init")
	return dir
}

func TestSlug(t *testing.T) {
	long := strings.Repeat("ab ", 30)
	cases := map[string]string{
		"Sync Orders w/ ERP!":   "sync-orders-w-erp",
		"":                      "task",
		"!!!":                   "task",
		"  Hello   World  ":     "hello-world",
		strings.Repeat("a", 50): strings.Repeat("a", 40),
		"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa b": strings.Repeat("a", 39),
	}
	for in, want := range cases {
		if got := Slug(in); got != want {
			t.Errorf("Slug(%q) = %q, want %q", in, got, want)
		}
	}
	if got := Slug(long); len(got) > 40 || strings.HasSuffix(got, "-") {
		t.Errorf("Slug(long) = %q", got)
	}
}

func TestEnsureCreatesThenReuses(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	path, branch, err := Ensure(context.Background(), io.Discard, repo, cache, "agent1", "MEG-7", "Sync Orders w/ ERP!")
	if err != nil {
		t.Fatal(err)
	}
	if branch != "megoo/MEG-7-sync-orders-w-erp" {
		t.Fatalf("branch = %q", branch)
	}
	if want := filepath.Join(cache, "worktrees", "agent1", "MEG-7"); path != want {
		t.Fatalf("path = %q, want %q", path, want)
	}
	if _, err := os.Stat(filepath.Join(path, "a.txt")); err != nil {
		t.Fatalf("worktree not populated: %v", err)
	}
	if got := runGit(t, path, "rev-parse", "--abbrev-ref", "HEAD"); got != branch {
		t.Fatalf("HEAD = %q", got)
	}
	p2, b2, err := Ensure(context.Background(), io.Discard, repo, cache, "agent1", "MEG-7", "Sync Orders w/ ERP!")
	if err != nil || p2 != path || b2 != branch {
		t.Fatalf("reuse = %q %q %v", p2, b2, err)
	}
}

func TestEnsureExistingBranchWithoutWorktree(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	runGit(t, repo, "branch", "megoo/MEG-8-x")
	path, branch, err := Ensure(context.Background(), io.Discard, repo, cache, "a", "MEG-8", "x")
	if err != nil {
		t.Fatal(err)
	}
	if got := runGit(t, path, "rev-parse", "--abbrev-ref", "HEAD"); got != branch {
		t.Fatalf("HEAD = %q", got)
	}
}

func TestEnsureRejectsNonRepo(t *testing.T) {
	if _, _, err := Ensure(context.Background(), io.Discard, t.TempDir(), t.TempDir(), "a", "MEG-1", "t"); err == nil {
		t.Fatal("expected error")
	}
}

func TestEnsureRefusesStaleDirectory(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	stale := filepath.Join(cache, "worktrees", "a", "MEG-9")
	if err := os.MkdirAll(stale, 0o755); err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(stale, "keep.txt")
	os.WriteFile(marker, []byte("x"), 0o644)
	if _, _, err := Ensure(context.Background(), io.Discard, repo, cache, "a", "MEG-9", "t"); err == nil {
		t.Fatal("expected error")
	}
	if _, err := os.Stat(marker); err != nil {
		t.Fatal("stale directory was touched")
	}
}

func TestEnsureRejectsUnsafeIDs(t *testing.T) {
	bad := []string{"", "-x", "..", "../../x", "a/b", `a\b`, filepath.Join(os.TempDir(), "abs"), ".hidden"}
	for _, v := range bad {
		for _, which := range []string{"task", "agent"} {
			repo, cache := newRepo(t), filepath.Join(t.TempDir(), "cache")
			agent, key := "agent1", "MEG-1"
			if which == "task" {
				key = v
			} else {
				agent = v
			}
			if _, _, err := Ensure(context.Background(), io.Discard, repo, cache, agent, key, "t"); err == nil {
				t.Errorf("%s=%q: expected error", which, v)
			}
			if _, err := os.Stat(cache); err == nil {
				t.Errorf("%s=%q: created %s", which, v, cache)
			}
		}
	}
}

func TestEnsureRunsNoRepoHooks(t *testing.T) {
	repo := newRepo(t)
	marker := filepath.Join(t.TempDir(), "ran")
	hook := "#!/bin/sh\necho ran >> \"" + filepath.ToSlash(marker) + "\"\n"
	if err := os.WriteFile(filepath.Join(repo, ".git", "hooks", "post-checkout"), []byte(hook), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, _, err := Ensure(context.Background(), io.Discard, repo, t.TempDir(), "agent-1", "MEG-1", "Title"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("post-checkout hook ran")
	}
}

func TestMain(m *testing.M) {
	// The test binary doubles as a git that hangs, for the timeout test.
	if os.Getenv("WORKTREE_FAKE_GIT") == "1" {
		time.Sleep(time.Minute)
		os.Exit(0)
	}
	// It is also a smudge filter that hangs, so a real git worktree add stalls
	// mid-checkout, after git registered the worktree with an initializing lock.
	if os.Getenv("WORKTREE_HANG_SMUDGE") == "1" {
		if m := os.Getenv("WORKTREE_SMUDGE_STARTED"); m != "" {
			_ = os.WriteFile(m, []byte("x"), 0o644)
		}
		time.Sleep(time.Minute)
		os.Exit(0)
	}
	// It is also another process holding a worktree's use lock until it is killed.
	if p := os.Getenv("WORKTREE_HOLD_USE"); p != "" {
		if _, err := TryUse(p, time.Now()); err != nil {
			os.Exit(2)
		}
		_ = os.WriteFile(os.Getenv("WORKTREE_HOLD_READY"), []byte("x"), 0o644)
		time.Sleep(time.Minute)
		os.Exit(0)
	}
	os.Exit(m.Run())
}

func TestEnsureTimesOutOnAHangingGit(t *testing.T) {
	repo := newRepo(t)
	t.Setenv("WORKTREE_FAKE_GIT", "1")
	restore := gitstate.OverrideForTest(os.Args[0], 300*time.Millisecond)
	defer restore()
	start := time.Now()
	if _, _, err := Ensure(context.Background(), io.Discard, repo, t.TempDir(), "agent-1", "MEG-1", "Title"); err == nil {
		t.Fatal("a hanging git must make Ensure fail")
	}
	if time.Since(start) > 10*time.Second {
		t.Fatal("did not time out")
	}
}

func TestEnsureStartsFromGivenPoint(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	runGit(t, repo, "checkout", "-q", "-b", "develop")
	if err := os.WriteFile(filepath.Join(repo, "d.txt"), []byte("d"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit(t, repo, "add", ".")
	runGit(t, repo, "commit", "-q", "-m", "d")
	tip := runGit(t, repo, "rev-parse", "develop")
	runGit(t, repo, "checkout", "-q", "-")
	path, _, created, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-10", "x", "",
		func() (string, error) { return "develop", nil })
	if err != nil || !created {
		t.Fatalf("created=%v err=%v", created, err)
	}
	if got := runGit(t, path, "rev-parse", "HEAD"); got != tip {
		t.Fatalf("HEAD = %s, want develop's tip %s", got, tip)
	}
}

func TestEnsureReuseDoesNotCallStartPoint(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	never := func() (string, error) { t.Fatal("startPoint called"); return "", nil }
	if _, _, _, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-11", "x", "",
		func() (string, error) { return "", nil }); err != nil {
		t.Fatal(err)
	}
	if _, _, created, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-11", "x", "", never); err != nil || created {
		t.Fatalf("created=%v err=%v", created, err)
	}
	runGit(t, repo, "branch", "megoo/MEG-12-x")
	if _, _, created, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-12", "x", "", never); err != nil || created {
		t.Fatalf("existing branch: created=%v err=%v", created, err)
	}
}

func TestEnsureStartPointErrorReturnedAsIs(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	boom := errors.New("start_branch_missing")
	_, _, _, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-13", "x", "",
		func() (string, error) { return "", boom })
	if !errors.Is(err, boom) {
		t.Fatalf("err = %v", err)
	}
	if _, e := os.Stat(filepath.Join(cache, "worktrees", "a", "MEG-13")); !os.IsNotExist(e) {
		t.Fatalf("a worktree was left behind: %v", e)
	}
}

// A second agent on the same clone (piece 4: the pull request's reviewer) gets the task's branch while the task's
// own agent has it checked out: git refuses a second checkout of a branch, so the reviewer's worktree is detached at
// the branch's commit, and the task's worktree keeps its branch.
func TestEnsureSecondAgentGetsADetachedWorktree(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	first, branch, err := Ensure(context.Background(), io.Discard, repo, cache, "agent1", "MEG-9", "Review me")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(first, "b.txt"), []byte("b"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit(t, first, "add", ".")
	runGit(t, first, "commit", "-q", "-m", "work")
	tip := runGit(t, first, "rev-parse", "HEAD")

	second, b2, err := Ensure(context.Background(), io.Discard, repo, cache, "agent2", "MEG-9", "Review me")
	if err != nil {
		t.Fatalf("second agent: %v", err)
	}
	if b2 != branch || second == first {
		t.Fatalf("second = %q %q", second, b2)
	}
	if got := runGit(t, second, "rev-parse", "HEAD"); got != tip {
		t.Fatalf("second HEAD = %q, want the branch tip %q", got, tip)
	}
	if got := runGit(t, second, "rev-parse", "--abbrev-ref", "HEAD"); got != "HEAD" {
		t.Fatalf("second worktree is on %q, want a detached HEAD", got)
	}
	if got := runGit(t, first, "rev-parse", "--abbrev-ref", "HEAD"); got != branch {
		t.Fatalf("first worktree moved to %q", got)
	}
	// and it is reused as it is on the next run
	again, _, err := Ensure(context.Background(), io.Discard, repo, cache, "agent2", "MEG-9", "Review me")
	if err != nil || again != second {
		t.Fatalf("reuse = %q %v", again, err)
	}
}

func TestEnsureNewBranchHasNoUpstream(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	origin := filepath.Join(t.TempDir(), "o.git")
	runGit(t, filepath.Dir(origin), "init", "-q", "--bare", origin)
	runGit(t, repo, "remote", "add", "origin", origin)
	runGit(t, repo, "push", "-q", "origin", "HEAD:develop")
	runGit(t, repo, "fetch", "-q", "origin")
	cfg, err := os.ReadFile(filepath.Join(repo, ".git", "config"))
	if err != nil {
		t.Fatal(err)
	}
	_, _, created, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-14", "x", "",
		func() (string, error) { return "origin/develop", nil })
	if err != nil || !created {
		t.Fatalf("created=%v err=%v", created, err)
	}
	if exec.Command("git", "-C", repo, "config", "--get", "branch.megoo/MEG-14-x.remote").Run() == nil {
		t.Fatal("the new branch has an upstream")
	}
	if after, _ := os.ReadFile(filepath.Join(repo, ".git", "config")); string(after) != string(cfg) {
		t.Fatalf("the shared config changed:\n%s", after)
	}
}

func TestAgentTag(t *testing.T) {
	for in, want := range map[string]string{"b018a389-7134-4a77-81dd-4fa41150d9cd": "b018a389", "AB_c": "ab-c"} {
		if got := AgentTag(in); got != want {
			t.Errorf("AgentTag(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestEnsureWithTagNamesTheBranch(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	path, branch, _, err := EnsureFrom(context.Background(), io.Discard, repo, cache, "a", "MEG-Q3", "Which header?",
		"agent1ab", nil)
	if err != nil {
		t.Fatal(err)
	}
	if branch != "megoo/MEG-Q3-agent1ab-which-header" {
		t.Fatalf("branch = %q", branch)
	}
	if got := runGit(t, path, "rev-parse", "--abbrev-ref", "HEAD"); got != branch {
		t.Fatalf("worktree is on %q", got)
	}
}
